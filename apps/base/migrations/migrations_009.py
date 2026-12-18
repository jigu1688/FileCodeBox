import json

from tortoise import connections


def _col_name(column) -> str:
    return column[1] if isinstance(column, (tuple, list)) else column["name"]


async def _ensure_presign_table(conn) -> None:
    """兼容从旧版 fork 升级：旧版曾占用 migrations_003.py 文件名。"""
    await conn.execute_script(
        """
        CREATE TABLE IF NOT EXISTS presignuploadsession (
            id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
            upload_id VARCHAR(36) NOT NULL UNIQUE,
            file_name VARCHAR(255) NOT NULL,
            file_size BIGINT NOT NULL,
            save_path VARCHAR(512) NOT NULL,
            mode VARCHAR(10) NOT NULL,
            expire_value INT NOT NULL DEFAULT 1,
            expire_style VARCHAR(20) NOT NULL DEFAULT 'day',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_presignuploadsession_upload_id
            ON presignuploadsession (upload_id);
        """
    )


async def _ensure_collection_box_schema(conn) -> None:
    await conn.execute_script(
        """
        CREATE TABLE IF NOT EXISTS collectionbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code VARCHAR(255) NOT NULL UNIQUE,
            name VARCHAR(255) NOT NULL,
            description TEXT,
            max_file_size BIGINT DEFAULT 0,
            allowed_extensions VARCHAR(255),
            expired_at TIMESTAMP,
            max_files INTEGER DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_collectionbox_code
            ON collectionbox (code);
        """
    )

    result = await conn.execute_query("PRAGMA table_info(filecodes)")
    columns = result[1] if result and len(result) > 1 else []
    if columns and not any(_col_name(col) == "collection_box_id" for col in columns):
        await conn.execute_script(
            'ALTER TABLE filecodes ADD COLUMN collection_box_id INTEGER;'
        )
    elif not columns:
        # 非 SQLite 数据库兜底检查
        try:
            await conn.execute_query("SELECT collection_box_id FROM filecodes LIMIT 1")
        except Exception:
            await conn.execute_script(
                "ALTER TABLE filecodes ADD COLUMN collection_box_id INTEGER;"
            )

    await conn.execute_script(
        """
        CREATE INDEX IF NOT EXISTS idx_filecodes_collection_box_id
            ON filecodes (collection_box_id);
        """
    )


async def _ensure_2026_theme_choice(conn) -> None:
    rows = await conn.execute_query_dict(
        "SELECT id, value FROM keyvalue WHERE key = 'settings'"
    )
    for row in rows:
        value = row["value"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if not isinstance(value, dict):
            continue
        themes_list = value.get("themes_choices")
        if not isinstance(themes_list, list):
            continue
        if not any(isinstance(t, dict) and t.get("name") == "2026" for t in themes_list):
            themes_list.append(
                {
                    "name": "2026",
                    "key": "themes/2026",
                    "author": "Antigravity",
                    "version": "1.0",
                }
            )
            value["themes_choices"] = themes_list
            await conn.execute_query(
                "UPDATE keyvalue SET value = ? WHERE id = ?",
                [json.dumps(value, ensure_ascii=False), row["id"]],
            )


async def migrate():
    conn = connections.get("default")
    await _ensure_presign_table(conn)
    await _ensure_collection_box_schema(conn)
    await _ensure_2026_theme_choice(conn)
