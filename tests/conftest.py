"""测试基础设施：内存库 + 每用例独立事务 + 依赖覆盖。"""

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.llm.provider import MockProvider, get_llm
from app.main import app
from app.models import Base
from app.session import SessionStore, get_session_store

test_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(
    bind=test_engine, autoflush=False, expire_on_commit=False
)


def _override_get_db():
    db = TestSessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@pytest.fixture()
def db_session():
    """直接给测试用的裸 Session（不走 HTTP，测数据生成器和领域逻辑）。"""
    os.environ["TESTING"] = "1"
    Base.metadata.create_all(bind=test_engine)
    yield TestSessionLocal()
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture()
def llm_mock() -> MockProvider:
    """每用例独立的 Mock LLM。"""
    return MockProvider()


@pytest.fixture()
def client(llm_mock: MockProvider) -> TestClient:
    os.environ["TESTING"] = "1"
    store = SessionStore()  # 一个测试内共享同一个会话存储
    Base.metadata.create_all(bind=test_engine)
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_llm] = lambda: llm_mock
    app.dependency_overrides[get_session_store] = lambda: store
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=test_engine)
