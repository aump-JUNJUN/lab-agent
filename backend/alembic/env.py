"""Alembic 运行入口：命令行执行 upgrade / revision 时会加载本文件。"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# 项目配置与 ORM 基类：用来拿数据库地址、模型元数据
from app.config import settings
from app.database import Base

# Alembic 配置对象，可读 alembic.ini，也能在代码里改选项
config = context.config

# 必须导入全部模型模块，表才会注册进 Base.metadata；
# 漏导的表，autogenerate 会当成“不存在”而漏生成
from app.models import (  # noqa: F401
    equipment,
    lab,
    lab_schedule,
    request_idempotency,
    reservation,
    training,
    user,
)

# 不要把密码写死在 alembic.ini，统一用 .env / settings
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL.replace("%", "%%"),)

# autogenerate 对比的“目标结构”：当前代码里的表定义
target_metadata = Base.metadata

# 沿用 alembic.ini 里的日志配置（有 ini 时才生效）
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def run_migrations_offline() -> None:
    """离线模式：不连真实数据库，只把 SQL 打印出来。

    用法示例：alembic upgrade head --sql
    适合审阅将要执行的语句，或交给 DBA 手工执行。
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        # 把绑定参数写成字面量，输出可直接阅读的 SQL
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连上数据库，真正执行迁移（日常默认走这里）。"""

    # 分支 1：外部已注入 connection（测试/脚本调用 Alembic 时用）
    # 有现成连接就复用，避免再新建 Engine
    connectable = config.attributes.get("connection")
    if connectable is not None:
        context.configure(
            connection=connectable,
            target_metadata=target_metadata,
            # 对比时检查字段类型变化
            compare_type=True,
            # 对比时检查服务端默认值变化
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    # 分支 2：命令行 alembic upgrade 的常规路径——自己建 Engine
    # NullPool：迁移用完即丢连接，不占长期连接池
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            # SQLite 改表常需 batch 模式；MySQL 开着一般也无妨
            render_as_batch=True,
        )

        with context.begin_transaction():
            context.run_migrations()


# 根据是否带 --sql 决定走离线还是在线
if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

