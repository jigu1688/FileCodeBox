import asyncio
import glob
import importlib
import inspect
import os
import re
from contextlib import asynccontextmanager
from typing import IO

from tortoise import Tortoise

from core.logger import logger
from core.settings import data_root


_DB_FILE = os.path.join(data_root, "filecodebox.db")
_STARTUP_LOCK_FILE = os.path.join(data_root, "filecodebox.startup.lock")


def get_db_type(db_url: str) -> str:
    if db_url.startswith("postgres") or db_url.startswith("postgresql"):
        return "postgres"
    if db_url.startswith("mysql"):
        return "mysql"
    return "sqlite"


def translate_sql(sql: str, db_type: str) -> str:
    if db_type == "sqlite":
        return sql

    # Strip double quotes around table and column names for MySQL/Postgres compatibility
    sql = sql.replace('"', "")

    if db_type == "mysql":
        sql = re.sub(r"\bAUTOINCREMENT\b", "AUTO_INCREMENT", sql, flags=re.IGNORECASE)
        sql = sql.replace("TIMESTAMPTZ", "TIMESTAMP")
        return sql

    if db_type == "postgres":
        sql = re.sub(
            r"\bid\s+INTEGER\s+(?:NOT\s+NULL\s+)?PRIMARY\s+KEY\s+AUTOINCREMENT\b",
            "id SERIAL PRIMARY KEY",
            sql,
            flags=re.IGNORECASE,
        )
        sql = re.sub(
            r"\bPRIMARY\s+KEY\s+AUTOINCREMENT\b",
            "PRIMARY KEY",
            sql,
            flags=re.IGNORECASE,
        )
        return sql

    return sql


def format_placeholder(query_str: str, db_type: str) -> str:
    if db_type == "postgres":
        count = [0]

        def repl(_match):
            count[0] += 1
            return f"${count[0]}"

        return re.sub(r"\?", repl, query_str)
    if db_type == "mysql":
        return query_str.replace("?", "%s")
    return query_str


def get_db_config() -> dict:
    return {
        "connections": {
            "default": {
                "engine": "tortoise.backends.sqlite",
                "credentials": {
                    "file_path": _DB_FILE,
                    "journal_mode": "WAL",
                    "busy_timeout": 10000,
                    "foreign_keys": "ON",
                    # 小内存 VPS 下的 IOPS 与内存折中。Tortoise 的 SqliteClient 会把
                    # credentials 中 file_path 以外的键逐条执行成 PRAGMA，且 SQLite
                    # 后端只维持单条连接，因此这些设置在进程生命周期内全局生效。
                    # synchronous=NORMAL：WAL 下应用崩溃不丢已提交事务，
                    #   仅 OS/断电可能丢最后若干事务，省去每次提交的 fsync。
                    # temp_store=MEMORY：临时表与排序走内存，小库收益明显；
                    #   后台大排序的内存峰值需在压测中关注。
                    # cache_size=-8000：page cache 上限约 8MB（负数单位为 KiB）。
                    "synchronous": "NORMAL",
                    "temp_store": "MEMORY",
                    "cache_size": -8000,
                },
            }
        },
        "apps": {
            "models": {
                "models": ["apps.base.models"],
                "default_connection": "default",
            }
        },
        "use_tz": False,
        "timezone": "Asia/Shanghai",
    }


def _lock_file(file_obj: IO[str]) -> None:
    if os.name == "nt":
        import msvcrt

        # Windows 需要锁定至少 1 字节
        if os.fstat(file_obj.fileno()).st_size == 0:
            file_obj.write("0")
            file_obj.flush()
        msvcrt.locking(file_obj.fileno(), msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(file_obj.fileno(), fcntl.LOCK_EX)


def _unlock_file(file_obj: IO[str]) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(file_obj.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(file_obj.fileno(), fcntl.LOCK_UN)


@asynccontextmanager
async def db_startup_lock():
    os.makedirs(data_root, exist_ok=True)
    lock_file = open(_STARTUP_LOCK_FILE, "a+", encoding="utf-8")
    try:
        await asyncio.to_thread(_lock_file, lock_file)
        yield
    finally:
        await asyncio.to_thread(_unlock_file, lock_file)
        lock_file.close()


async def init_db():
    try:
        db_url = os.getenv("DATABASE_URL") or ""
        db_type = get_db_type(db_url) if db_url else "sqlite"

        if db_type == "postgres":
            try:
                import asyncpg  # noqa: F401
            except ImportError as exc:
                logger.error("【错误】检测到配置了 PostgreSQL 数据库，但未安装 asyncpg 驱动！")
                logger.error("【解决办法】请在运行前执行: pip install asyncpg")
                raise RuntimeError(
                    "PostgreSQL driver 'asyncpg' is not installed. Please run 'pip install asyncpg'"
                ) from exc
        elif db_type == "mysql":
            try:
                import aiomysql  # noqa: F401
            except ImportError as exc:
                logger.error("【错误】检测到配置了 MySQL 数据库，但未安装 aiomysql 驱动！")
                logger.error("【解决办法】请在运行前执行: pip install aiomysql")
                raise RuntimeError(
                    "MySQL driver 'aiomysql' is not installed. Please run 'pip install aiomysql'"
                ) from exc

        if not Tortoise._inited:
            if db_url and not db_url.startswith("sqlite"):
                url_config = {
                    "db_url": db_url,
                    "modules": {"models": ["apps.base.models"]},
                    "use_tz": False,
                    "timezone": "Asia/Shanghai",
                }
                sig = inspect.signature(Tortoise.init)
                if "_enable_global_fallback" in sig.parameters:
                    await Tortoise.init(_enable_global_fallback=True, **url_config)
                else:
                    await Tortoise.init(**url_config)
            else:
                await Tortoise.init(config=get_db_config())

        conn = Tortoise.get_connection("default")
        if db_type != "sqlite":
            original_execute_script = conn.execute_script
            original_execute_query = conn.execute_query

            async def patched_execute_script(script_str, *args, **kwargs):
                translated = translate_sql(script_str, db_type)
                statements = [stmt.strip() for stmt in translated.split(";") if stmt.strip()]
                for stmt in statements:
                    await original_execute_script(stmt, *args, **kwargs)

            async def patched_execute_query(query_str, *args, **kwargs):
                translated_query = translate_sql(query_str, db_type)
                translated_query = format_placeholder(translated_query, db_type)
                return await original_execute_query(translated_query, *args, **kwargs)

            conn.execute_script = patched_execute_script  # type: ignore[method-assign]
            conn.execute_query = patched_execute_query  # type: ignore[method-assign]

        async with db_startup_lock():
            # 创建migrations表
            await conn.execute_script("""
                CREATE TABLE IF NOT EXISTS migrates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    migration_file VARCHAR(255) NOT NULL UNIQUE,
                    executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # 执行迁移
            await execute_migrations()

    except Exception as e:
        logger.error(f"数据库初始化失败: {str(e)}")
        raise


async def execute_migrations():
    """执行数据库迁移"""
    try:
        # 收集迁移文件
        migration_files = []
        for root, dirs, files in os.walk("apps"):
            if "migrations" in dirs:
                migration_path = os.path.join(root, "migrations")
                migration_files.extend(glob.glob(os.path.join(migration_path, "migrations_*.py")))

        # 按文件名排序
        migration_files.sort()

        for migration_file in migration_files:
            file_name = os.path.basename(migration_file)

            # 检查是否已执行
            executed = await Tortoise.get_connection("default").execute_query(
                "SELECT id FROM migrates WHERE migration_file = ?", [file_name]
            )

            if not executed[1]:
                logger.info(f"执行迁移: {file_name}")
                # 导入并执行migration
                module_path = migration_file.replace("/", ".").replace("\\", ".").replace(".py", "")
                try:
                    migration_module = importlib.import_module(module_path)
                    if hasattr(migration_module, "migrate"):
                        await migration_module.migrate()
                        # 记录执行
                        await Tortoise.get_connection("default").execute_query(
                            "INSERT INTO migrates (migration_file) VALUES (?)",
                            [file_name]
                        )
                        logger.info(f"迁移完成: {file_name}")
                except Exception as e:
                    logger.error(f"迁移 {file_name} 执行失败: {str(e)}")
                    raise

    except Exception as e:
        logger.error(f"迁移过程发生错误: {str(e)}")
        raise
