import asyncio
import os
import random
import string
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from apps.admin.dependencies import admin_required, verify_token
from apps.base.models import CollectionBox, FileCodes
from apps.base.quota import release_storage, reserve_storage
from apps.base.services import (
    get_stored_download,
    response_from_download,
    rollback_saved_file,
    stored_file_of,
    validate_file_size,
)
from apps.base.utils import get_file_path_name, get_random_code, ip_limit
from core.response import APIResponse
from core.settings import data_root, settings
from core.storage import FileStorageInterface, StoredDownload, storages

collect_api = APIRouter(prefix="", tags=["文件收集柜"])


class CollectionBoxCreate(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = None
    max_file_size: Optional[int] = 0  # 字节为单位，0表示不限制
    allowed_extensions: Optional[str] = None  # 逗号分隔的扩展名，例如 "jpg,png"
    expired_at: Optional[datetime] = None
    max_files: Optional[int] = 0  # 0表示不限制
    code: Optional[str] = Field(None, max_length=20)  # 自定义提取码，最长 20 位


async def _read_stored_download_bytes(download: StoredDownload) -> Optional[bytes]:
    if download.path is not None:
        if download.path.exists():
            return await asyncio.to_thread(download.path.read_bytes)
        return None
    if download.content is not None:
        return download.content
    if download.stream_factory is not None:
        stream = download.stream_factory()
        chunks: list[bytes] = []
        if hasattr(stream, "__aiter__"):
            async for chunk in stream:
                chunks.append(chunk)
        else:
            for chunk in stream:
                chunks.append(chunk)
        return b"".join(chunks)
    return None


async def _build_box_zip(box_id: int, files: list[FileCodes]) -> Path:
    file_storage: FileStorageInterface = storages[settings.file_storage]()
    temp_dir = Path(data_root) / "temp_zips"
    temp_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"collect_{box_id}_{uuid.uuid4().hex}.zip"
    temp_file_path = temp_dir / zip_name

    entries: list[tuple[str, Optional[Path], Optional[bytes]]] = []
    used_names: dict[str, int] = {}
    for f in files:
        raw_name = f"{f.prefix}{f.suffix}" or f.code
        count = used_names.get(raw_name, 0)
        used_names[raw_name] = count + 1
        if count > 0:
            stem, ext = os.path.splitext(raw_name)
            arcname = f"{stem}_{count}{ext}"
        else:
            arcname = raw_name

        try:
            download = await get_stored_download(f, file_storage)
            if download.path is not None and download.path.exists():
                entries.append((arcname, download.path, None))
            else:
                content = await _read_stored_download_bytes(download)
                if content is not None:
                    entries.append((arcname, None, content))
        except Exception:
            continue

    def _write_zip():
        with zipfile.ZipFile(temp_file_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for arcname, local_path, content in entries:
                if local_path is not None:
                    zip_file.write(local_path, arcname)
                elif content is not None:
                    zip_file.writestr(arcname, content)

    await asyncio.to_thread(_write_zip)
    return temp_file_path


def _require_admin_or_query_token(request: Request, token: Optional[str] = None) -> dict:
    authorization = request.headers.get("authorization")
    if authorization and authorization.startswith("Bearer "):
        try:
            payload = verify_token(authorization.split(" ", 1)[1].strip())
            if payload.get("is_admin", False):
                return payload
        except ValueError:
            pass
    if token:
        try:
            payload = verify_token(token.replace(" ", "+"))
            if payload.get("is_admin", False):
                return payload
        except ValueError:
            pass
    raise HTTPException(status_code=401, detail="未授权或授权校验失败")


# ==========================================
# 管理员 API (Admin APIs)
# ==========================================


@collect_api.post("/api/admin/collect/create")
async def create_box(data: CollectionBoxCreate, admin: dict = Depends(admin_required)):
    if data.code:
        custom_code = data.code.lower().strip()
        if not custom_code.isalnum() or len(custom_code) < 3 or len(custom_code) > 20:
            raise HTTPException(status_code=400, detail="自定义提取码必须为 3-20 位英文或数字")

        if (
            await CollectionBox.filter(code=custom_code).exists()
            or await FileCodes.filter(code=custom_code).exists()
        ):
            raise HTTPException(status_code=400, detail="该提取码已被占用，请使用其他提取码")
        code = custom_code
    else:
        chars = string.ascii_lowercase + string.digits
        while True:
            code = "".join(random.choice(chars) for _ in range(5))
            if (
                not await CollectionBox.filter(code=code).exists()
                and not await FileCodes.filter(code=code).exists()
            ):
                break

    box = await CollectionBox.create(
        code=code,
        name=data.name,
        description=data.description,
        max_file_size=data.max_file_size or 0,
        allowed_extensions=data.allowed_extensions,
        expired_at=data.expired_at,
        max_files=data.max_files or 0,
    )
    return APIResponse(detail={"code": code, "id": box.id})


@collect_api.get("/api/admin/collect/list")
async def list_boxes(admin: dict = Depends(admin_required)):
    boxes = await CollectionBox.all().order_by("-created_at")
    result = []
    for box in boxes:
        collected_count = await FileCodes.filter(collection_box_id=box.id).count()
        result.append(
            {
                "id": box.id,
                "code": box.code,
                "name": box.name,
                "description": box.description,
                "max_file_size": box.max_file_size,
                "allowed_extensions": box.allowed_extensions,
                "expired_at": box.expired_at.isoformat() if box.expired_at else None,
                "max_files": box.max_files,
                "created_at": box.created_at.isoformat(),
                "collected_count": collected_count,
            }
        )
    return APIResponse(detail=result)


@collect_api.get("/api/admin/collect/{box_id}/files")
async def get_box_files(box_id: int, admin: dict = Depends(admin_required)):
    box = await CollectionBox.filter(id=box_id).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    files = await FileCodes.filter(collection_box_id=box_id).order_by("-created_at")
    result = []
    for f in files:
        result.append(
            {
                "id": f.id,
                "code": f.code,
                "prefix": f.prefix,
                "suffix": f.suffix,
                "size": f.size,
                "created_at": f.created_at.isoformat(),
                "download_url": f"/api/admin/collect/file/{f.id}/download",
            }
        )
    return APIResponse(
        detail={
            "box": {
                "id": box.id,
                "code": box.code,
                "name": box.name,
                "description": box.description,
            },
            "files": result,
        }
    )


@collect_api.get("/api/admin/collect/file/{file_id}/download")
async def download_collected_file(file_id: int, admin: dict = Depends(admin_required)):
    file_code = await FileCodes.filter(id=file_id).first()
    if not file_code or not file_code.collection_box_id:
        raise HTTPException(status_code=404, detail="文件不存在")

    file_storage: FileStorageInterface = storages[settings.file_storage]()
    return response_from_download(await get_stored_download(file_code, file_storage))


@collect_api.delete("/api/admin/collect/{box_id}")
async def delete_box(box_id: int, admin: dict = Depends(admin_required)):
    box = await CollectionBox.filter(id=box_id).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    files = await FileCodes.filter(collection_box_id=box_id).all()
    file_storage: FileStorageInterface = storages[settings.file_storage]()
    for f in files:
        try:
            await file_storage.delete_file(stored_file_of(f))
        except Exception:
            pass
        await f.delete()

    await box.delete()
    return APIResponse(detail="删除成功")


def cleanup_temp_file(file_path: str):
    try:
        path = Path(file_path)
        if path.exists():
            path.unlink()
    except Exception:
        pass


@collect_api.get("/api/admin/collect/{box_id}/zip")
async def download_box_zip(
    box_id: int,
    background_tasks: BackgroundTasks,
    admin: dict = Depends(admin_required),
):
    box = await CollectionBox.filter(id=box_id).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    files = await FileCodes.filter(collection_box_id=box_id).all()
    if not files:
        raise HTTPException(status_code=400, detail="该收集箱暂无文件")

    temp_file_path = await _build_box_zip(box_id, files)
    background_tasks.add_task(cleanup_temp_file, str(temp_file_path))

    encoded_filename = quote(f"{box.name}_收集文件.zip", safe="")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
        "Accept-Ranges": "bytes",
    }
    return FileResponse(
        path=temp_file_path,
        media_type="application/zip",
        headers=headers,
    )


@collect_api.get("/api/admin/collect/{box_id}/zip/prepare")
async def prepare_box_zip(box_id: int, admin: dict = Depends(admin_required)):
    box = await CollectionBox.filter(id=box_id).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    files = await FileCodes.filter(collection_box_id=box_id).all()
    if not files:
        raise HTTPException(status_code=400, detail="该收集箱暂无文件")

    temp_file_path = await _build_box_zip(box_id, files)
    return APIResponse(detail={"zip_name": temp_file_path.name})


@collect_api.get("/api/admin/collect/zip/download/{zip_name}")
async def download_box_zip_file(
    zip_name: str,
    request: Request,
    token: Optional[str] = None,
):
    _require_admin_or_query_token(request, token)

    if ".." in zip_name or "/" in zip_name or "\\" in zip_name:
        raise HTTPException(status_code=400, detail="非法的文件名称")

    temp_dir = Path(data_root) / "temp_zips"
    temp_file_path = temp_dir / zip_name

    if not temp_file_path.exists():
        raise HTTPException(status_code=404, detail="打包文件已过期或不存在，请重新打包下载")

    box_name = "收集文件"
    try:
        parts = zip_name.split("_")
        if len(parts) >= 2 and parts[0] == "collect":
            box_id = int(parts[1])
            box = await CollectionBox.filter(id=box_id).first()
            if box:
                box_name = box.name
    except Exception:
        pass

    encoded_filename = quote(f"{box_name}_收集文件.zip", safe="")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
        "Accept-Ranges": "bytes",
    }
    return FileResponse(
        path=temp_file_path,
        media_type="application/zip",
        headers=headers,
    )


# ==========================================
# 公开 API (Public APIs)
# ==========================================


@collect_api.get("/api/collect/{code}")
async def get_box_info(code: str):
    box = await CollectionBox.filter(code=code).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    if await box.is_expired():
        return APIResponse(code=400, detail="该收集箱已过期")

    collected_count = await FileCodes.filter(collection_box_id=box.id).count()
    if box.max_files > 0 and collected_count >= box.max_files:
        return APIResponse(code=400, detail="该收集箱文件数量已达上限")

    return APIResponse(
        detail={
            "id": box.id,
            "code": box.code,
            "name": box.name,
            "description": box.description,
            "max_file_size": box.max_file_size,
            "allowed_extensions": box.allowed_extensions,
            "expired_at": box.expired_at.isoformat() if box.expired_at else None,
            "max_files": box.max_files,
            "collected_count": collected_count,
        }
    )


@collect_api.post("/api/collect/{code}/upload")
async def upload_to_box(
    code: str,
    file: UploadFile = File(...),
    ip: str = Depends(ip_limit["upload"]),
):
    box = await CollectionBox.filter(code=code).first()
    if not box:
        raise HTTPException(status_code=404, detail="收集箱不存在")

    if await box.is_expired():
        raise HTTPException(status_code=400, detail="该收集箱已过期")

    collected_count = await FileCodes.filter(collection_box_id=box.id).count()
    if box.max_files > 0 and collected_count >= box.max_files:
        raise HTTPException(status_code=400, detail="该收集箱文件数量已达上限")

    max_size = box.max_file_size if box.max_file_size > 0 else settings.upload_size
    file_size = await validate_file_size(file, max_size)

    filename = file.filename or ""
    _, ext = os.path.splitext(filename)
    ext = ext.lstrip(".").lower()

    if box.allowed_extensions:
        allowed_list = [
            x.strip().lower() for x in box.allowed_extensions.split(",") if x.strip()
        ]
        if ext not in allowed_list:
            raise HTTPException(
                status_code=400,
                detail=f"不支持的文件格式。允许的格式：{box.allowed_extensions}",
            )

    path, suffix, prefix, uuid_file_name, save_path = await get_file_path_name(file)
    file_storage: FileStorageInterface = storages[settings.file_storage]()
    reservation_token = f"collect:{uuid.uuid4().hex}"
    await reserve_storage(reservation_token, file_size, ttl_seconds=3600)
    try:
        await file_storage.save_file(file.file, save_path, file.content_type)
        file_code = await get_random_code(style="string")
        await FileCodes.create(
            code=file_code,
            prefix=prefix,
            suffix=suffix,
            uuid_file_name=uuid_file_name,
            file_path=path,
            size=file_size,
            collection_box_id=box.id,
            expired_at=box.expired_at,
            expired_count=-1,
        )
    except Exception:
        await rollback_saved_file(
            file_storage, path, uuid_file_name, context="收集柜上传"
        )
        raise
    finally:
        await release_storage(reservation_token)

    ip_limit["upload"].add_ip(ip)
    return APIResponse(detail={"code": file_code, "name": filename})
