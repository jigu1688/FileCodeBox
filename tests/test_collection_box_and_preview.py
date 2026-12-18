"""Integration tests for Collection Box, Preview, and 2026 Theme routes."""
import io
import zipfile

import pytest

from core.settings import settings
from core.utils import get_select_token
from tests.conftest import TEST_ADMIN_PASSWORD


async def _admin_login(client) -> str:
    resp = await client.post("/admin/login", json={"password": TEST_ADMIN_PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["detail"]["token"]


@pytest.mark.asyncio
class TestCollectionBoxAndPreview:
    async def test_collection_box_full_lifecycle(self, initialized_client):
        token = await _admin_login(initialized_client)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Create collection box
        create_resp = await initialized_client.post(
            "/api/admin/collect/create",
            json={
                "name": "作业收集箱",
                "description": "请上传实验报告",
                "allowed_extensions": "txt,md",
                "max_files": 5,
                "code": "box01",
            },
            headers=headers,
        )
        assert create_resp.status_code == 200, create_resp.text
        box_id = create_resp.json()["detail"]["id"]
        assert create_resp.json()["detail"]["code"] == "box01"

        # 2. List boxes
        list_resp = await initialized_client.get("/api/admin/collect/list", headers=headers)
        assert list_resp.status_code == 200
        boxes = list_resp.json()["detail"]
        assert len(boxes) == 1
        assert boxes[0]["code"] == "box01"
        assert boxes[0]["collected_count"] == 0

        # 3. Public box info
        info_resp = await initialized_client.get("/api/collect/box01")
        assert info_resp.status_code == 200
        assert info_resp.json()["detail"]["name"] == "作业收集箱"

        # 4. POST /share/select/ with box code resolves to collection box link
        select_box_resp = await initialized_client.post(
            "/share/select/", json={"code": "box01"}
        )
        assert select_box_resp.status_code == 200
        assert select_box_resp.json()["detail"]["text"] == "/collect/box01"

        # 5. Disallowed extension rejected
        bad_upload = await initialized_client.post(
            "/api/collect/box01/upload",
            files={"file": ("malware.exe", b"mz", "application/octet-stream")},
        )
        assert bad_upload.status_code == 400

        # 6. Upload allowed file to collection box
        upload_resp = await initialized_client.post(
            "/api/collect/box01/upload",
            files={"file": ("report.txt", b"hello collection box", "text/plain")},
        )
        assert upload_resp.status_code == 200, upload_resp.text
        file_code = upload_resp.json()["detail"]["code"]

        # 7. File inside collection box must NOT be publicly retrievable via /share/select/
        leak_resp = await initialized_client.post(
            "/share/select/", json={"code": file_code}
        )
        assert leak_resp.json()["code"] == 404

        # 8. Admin list box files & download single file
        files_resp = await initialized_client.get(
            f"/api/admin/collect/{box_id}/files", headers=headers
        )
        assert files_resp.status_code == 200
        files = files_resp.json()["detail"]["files"]
        assert len(files) == 1
        file_id = files[0]["id"]

        dl_resp = await initialized_client.get(
            f"/api/admin/collect/file/{file_id}/download", headers=headers
        )
        assert dl_resp.status_code == 200
        assert dl_resp.content == b"hello collection box"

        # 9. Admin prepare zip & download zip with query token
        prep_resp = await initialized_client.get(
            f"/api/admin/collect/{box_id}/zip/prepare", headers=headers
        )
        assert prep_resp.status_code == 200
        zip_name = prep_resp.json()["detail"]["zip_name"]

        zip_resp = await initialized_client.get(
            f"/api/admin/collect/zip/download/{zip_name}", params={"token": token}
        )
        assert zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            assert zf.namelist() == ["report.txt"]
            assert zf.read("report.txt") == b"hello collection box"

        # 10. Delete box cleans up files
        del_resp = await initialized_client.delete(
            f"/api/admin/collect/{box_id}", headers=headers
        )
        assert del_resp.status_code == 200

        after_info = await initialized_client.get("/api/collect/box01")
        assert after_info.status_code == 404

    async def test_preview_route_renders_safely_and_enforces_auth(self, initialized_client):
        share = await initialized_client.post(
            "/share/file/",
            data={"expire_value": 1, "expire_style": "day"},
            files={"file": ("demo</script>.txt", b"print('</script><script>alert(1)</script>')", "text/plain")},
        )
        assert share.status_code == 200, share.text
        code = share.json()["detail"]["code"]
        key = await get_select_token(code)

        # Invalid key -> 403
        bad = await initialized_client.get(f"/preview/{code}", params={"key": "wrong"})
        assert bad.status_code == 403

        # Valid key -> 200, script breakout escaped
        ok = await initialized_client.get(f"/preview/{code}", params={"key": key})
        assert ok.status_code == 200
        body = ok.text
        assert "\\u003c/script>" in body
        assert "</script><script>alert(1)" not in body

    async def test_2026_theme_and_collect_pages(self, initialized_client, monkeypatch):
        monkeypatch.setitem(settings.user_config, "themes_select", "themes/2026")
        home = await initialized_client.get("/")
        assert home.status_code == 200
        assert "upload_size" in home.text

        collect_page = await initialized_client.get("/collect/demo1")
        assert collect_page.status_code == 200

        collect_admin = await initialized_client.get("/collect/admin")
        assert collect_admin.status_code == 200

        traversal = await initialized_client.get("/assets-2024/../../core/settings.py")
        assert traversal.status_code == 404
