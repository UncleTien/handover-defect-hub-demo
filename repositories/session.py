from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from config.settings import database_url


def create_sessions(url: str | None = None) -> sessionmaker[Session]:
    engine = create_engine(
        url or database_url(), pool_pre_ping=True, hide_parameters=True,
        connect_args={"connect_timeout": 3},
    )
    return sessionmaker(engine, expire_on_commit=False)


def create_readonly_sessions(url: str | None = None) -> sessionmaker[Session]:
    """Sessions whose PostgreSQL transactions are READ ONLY: the Analytics page cannot write even by mistake.

    Pass the Demo URL explicitly; with no URL the configured (real) database is used. One factory per database,
    never shared, so a Demo session can never end up pointing at the real database or the other way round.
    """
    engine = create_engine(
        url or database_url(), pool_pre_ping=True, hide_parameters=True,
        connect_args={"connect_timeout": 3},
    ).execution_options(postgresql_readonly=True)
    return sessionmaker(engine, expire_on_commit=False)
