"""A bypass_perms() block covers only the code inside it, in its own thread."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from flask import Flask

from flask_more_smorest import Api, UserBlueprint, db, init_db, init_jwt
from flask_more_smorest.perms import clear_registration, init_fms
from flask_more_smorest.perms.base_perms_model import BasePermsModel
from flask_more_smorest.perms.models.abstract_user import AbstractUser

PASSWORD = "test-password"


@pytest.fixture(scope="module")
def user_model() -> type[AbstractUser]:
    """Define the user model dynamically to avoid import-side effects."""

    class ScopeUser(AbstractUser):
        __tablename__ = "users"

    return ScopeUser


@pytest.fixture(scope="module", autouse=True)
def _reset_registry() -> Iterator[None]:
    clear_registration()
    yield
    clear_registration()


@pytest.fixture
def app(user_model: type[AbstractUser], tmp_path: Path) -> Iterator[Flask]:
    app = Flask(__name__)
    app.config["TESTING"] = True
    # a file, not :memory:, so that each thread has its own connection
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{tmp_path / 'scope.db'}"
    app.config["API_TITLE"] = "Bypass Scope Test API"
    app.config["API_VERSION"] = "v1"
    app.config["OPENAPI_VERSION"] = "3.0.2"
    app.config["SECRET_KEY"] = "test-secret-key-bypass-scope"
    app.config["JWT_SECRET_KEY"] = "jwt-test-secret-key-bypass-scope"

    init_fms(user=user_model)
    init_db(app)
    init_jwt(app)
    Api(app).register_blueprint(UserBlueprint(model=user_model, schema=user_model.Schema))

    with app.app_context():
        db.create_all()
    yield app
    with app.app_context():
        db.drop_all()


def test_bypass_is_not_seen_by_another_thread(user_model: type[AbstractUser]) -> None:
    seen: list[bool] = []
    with user_model.bypass_perms():
        thread = threading.Thread(target=lambda: seen.append(user_model._perms_bypassed()))
        thread.start()
        thread.join()
        assert user_model._perms_bypassed() is True
    assert seen == [False]


def test_overlapping_blocks_in_two_threads_leave_no_bypass(user_model: type[AbstractUser]) -> None:
    a_in, b_in, a_out, b_out = (threading.Event() for _ in range(4))
    after: dict[str, bool] = {}

    def first() -> None:
        with user_model.bypass_perms():
            a_in.set()
            b_in.wait(5)
        a_out.set()
        b_out.wait(5)
        after["a"] = user_model._perms_bypassed()

    def second() -> None:
        a_in.wait(5)
        with user_model.bypass_perms():
            b_in.set()
            a_out.wait(5)
        b_out.set()
        after["b"] = user_model._perms_bypassed()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert user_model.perms_disabled is False
    assert user_model._perms_bypassed() is False
    assert after == {"a": False, "b": False}


def test_nested_blocks_restore(user_model: type[AbstractUser]) -> None:
    with user_model.bypass_perms():
        with user_model.bypass_perms():
            assert user_model._perms_bypassed() is True
        assert user_model._perms_bypassed() is True
    assert user_model._perms_bypassed() is False


class ParentModel(BasePermsModel):
    __abstract__ = True


class ChildModel(ParentModel):
    __abstract__ = True


def test_parent_bypass_covers_a_child_class() -> None:
    with ParentModel.bypass_perms():
        assert ChildModel._perms_bypassed() is True


def test_child_bypass_does_not_cover_the_parent_class() -> None:
    with ChildModel.bypass_perms():
        assert ParentModel._perms_bypassed() is False


def test_logins_in_threads_leave_the_checks_on(app: Flask, user_model: type[AbstractUser]) -> None:
    with app.app_context(), user_model.bypass_perms():
        plain = user_model(email="plain@example.com", password=PASSWORD)
        other = user_model(email="other@example.com", password=PASSWORD)
        db.session.add_all([plain, other])
        db.session.commit()
        other_id = other.id

    def log_in_unknown() -> None:
        client = app.test_client()
        for _ in range(25):
            client.post("/api/users/login/", json={"email": "nobody@example.com", "password": "x"})

    threads = [threading.Thread(target=log_in_unknown) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    client = app.test_client()
    login = client.post("/api/users/login/", json={"email": "plain@example.com", "password": PASSWORD})
    response = client.patch(
        f"/api/users/{other_id}",
        json={"email": "changed@example.com"},
        headers={"Authorization": f"Bearer {login.get_json()['access_token']}"},
    )
    assert response.status_code == 403


def test_one_record_can_be_switched_off(app: Flask, user_model: type[AbstractUser]) -> None:
    with app.app_context(), user_model.bypass_perms():
        record = user_model(email="record@example.com", password=PASSWORD)
        db.session.add(record)
        db.session.commit()

    with app.test_request_context():
        assert record._should_bypass_perms() is False
        record.perms_disabled = True
        assert record._should_bypass_perms() is True
        assert user_model._perms_bypassed() is False
