"""session= keyword, soft delete and slow-query log shared with more-fastapi."""

import logging
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from flask import Flask
from sqlalchemy.orm import Mapped, Session, mapped_column

from flask_more_smorest import (
    Api,
    BaseModel,
    BasePermsModel,
    CRUDBlueprint,
    CRUDMethod,
    SoftDeleteMixin,
    db,
    log_slow_queries,
)
from flask_more_smorest.crud.crud_blueprint import MethodConfig
from flask_more_smorest.error.exceptions import ForbiddenError, NotFoundError
from flask_more_smorest.perms.models import defaults as defaults_module


# Defined in a fixture: other modules' cleanup calls clear_mappers(), which unmaps import-time models.
@pytest.fixture(scope="module")
def models() -> SimpleNamespace:
    class Gadget(BaseModel):
        __tablename__ = "sd_gadget"
        name: Mapped[str] = mapped_column(sa.String(50))

    class Trashable(SoftDeleteMixin, BaseModel):
        __tablename__ = "sd_trashable"
        name: Mapped[str] = mapped_column(sa.String(50))

    class Locked(BasePermsModel):
        __tablename__ = "sd_locked"
        name: Mapped[str] = mapped_column(sa.String(50))

        def _can_write(self, user: object) -> bool:
            return False

    return SimpleNamespace(Gadget=Gadget, Trashable=Trashable, Locked=Locked)


def test_methods_accept_session(unit_app: Flask, models: SimpleNamespace) -> None:
    with unit_app.app_context():
        db.create_all()
        with Session(db.engine) as session:
            gadget = models.Gadget(name="a").save(session=session)
            assert gadget in session
            assert gadget not in db.session
            assert models.Gadget.get(gadget.id, session=session) is gadget
            assert models.Gadget.get_or_404(gadget.id, session=session) is gadget
            assert models.Gadget.get_by(name="a", session=session) is gadget
            assert models.Gadget.get_by_or_404(name="a", session=session) is gadget
            models.Gadget.check_exists(gadget.id, session=session)
            gadget.update(name="b", session=session)
            assert models.Gadget.get_by(name="b", session=session) is gadget
            gadget.delete(session=session)
            with pytest.raises(NotFoundError):
                models.Gadget.check_exists(gadget.id, session=session)


def test_bypass_perms_accepts_session(unit_app: Flask, models: SimpleNamespace) -> None:
    with unit_app.app_context():
        db.create_all()
    with unit_app.test_request_context(), Session(db.engine) as session:
        with models.Gadget.bypass_perms(session=session), models.Locked.bypass_perms(session=session):
            locked = models.Locked(name="a").save(session=session)
            locked.update(name="b", session=session)
            locked.delete(session=session)


def test_record_perms_disabled_still_works(unit_app: Flask, models: SimpleNamespace) -> None:
    with unit_app.app_context():
        db.create_all()
    with unit_app.test_request_context(), Session(db.engine) as session:
        locked = models.Locked(name="a")
        locked.perms_disabled = True
        locked.save(session=session)
        locked.update(name="b", session=session)
        locked.delete(session=session)


def test_delete_marks_soft_delete_row(unit_app: Flask, models: SimpleNamespace) -> None:
    with unit_app.app_context():
        db.create_all()
        row = models.Trashable(name="a").save()
        row_id = row.id
        row.delete()
        db.session.expire_all()
        stored = db.session.get_one(models.Trashable, row_id)
        assert stored.deleted_at is not None
        assert models.Trashable.get(row_id) is None


def test_marked_row_hidden_from_list_and_get(unit_app: Flask, models: SimpleNamespace) -> None:
    api = Api(unit_app)
    public: MethodConfig = {"public": True}
    api.register_blueprint(
        CRUDBlueprint(
            "trashables",
            __name__,
            model=models.Trashable,
            schema=models.Trashable.Schema,
            url_prefix="/trashables/",
            methods={CRUDMethod.INDEX: public, CRUDMethod.GET: public, CRUDMethod.DELETE: public},
        )
    )
    with unit_app.app_context():
        db.create_all()
        gone = models.Trashable(name="gone").save().id
        models.Trashable(name="kept").save()
    client = unit_app.test_client()

    assert client.delete(f"/trashables/{gone}").status_code == 204
    assert [r["name"] for r in client.get("/trashables/").get_json()] == ["kept"]
    assert client.get(f"/trashables/{gone}").status_code == 404


def test_log_slow_queries_warns(caplog: pytest.LogCaptureFixture) -> None:
    engine = sa.create_engine("sqlite://")
    log_slow_queries(engine, seconds=0)
    with caplog.at_level(logging.WARNING), engine.connect() as conn:
        conn.execute(sa.text("SELECT 1"))
    assert "Slow query (" in caplog.text
    assert "SELECT 1" in caplog.text


def test_update_accepts_only_mapped_names_and_setters(unit_app: Flask, models: SimpleNamespace) -> None:
    class Titled(models.Gadget):
        @property
        def title(self) -> str:
            return self.name

        @title.setter
        def title(self, value: str) -> None:
            self.name = value

    with unit_app.app_context():
        db.create_all()
        row = Titled(name="a").save()
        row.update(title="b")
        assert row.name == "b"
        for name in ("perms_disabled", "save", "nope"):
            with pytest.raises(AttributeError, match=f"has no attribute {name}"):
                row.update(**{name: True})
        user = defaults_module.User(email="a@example.com", password="secret")
        user.save()
        old_hash = user.password_hash
        with pytest.raises(AttributeError, match="has no attribute password_hash"):
            user.update(password_hash="x")
        assert user.password_hash == old_hash


def test_refusal_rolls_back_given_session(unit_app: Flask) -> None:
    class LiveOnly(SoftDeleteMixin, BasePermsModel):
        """Writable while not deleted, so the check of the marked record refuses."""

        __tablename__ = "sd_live_only"
        name: Mapped[str] = mapped_column(sa.String(20))

        def _can_write(self, user: object) -> bool:
            return self.deleted_at is None

    with unit_app.app_context():
        db.create_all()
        with LiveOnly.bypass_perms():
            row_id = LiveOnly(name="a").save().id
    with unit_app.test_request_context(), Session(db.engine) as session:
        row = session.get_one(LiveOnly, row_id)
        with pytest.raises(ForbiddenError):
            row.delete(session=session)
        session.commit()
        assert session.get_one(LiveOnly, row_id).deleted_at is None


def test_deleted_at_in_write_body_is_dropped(unit_app: Flask, models: SimpleNamespace) -> None:
    public: MethodConfig = {"public": True}
    Api(unit_app).register_blueprint(
        CRUDBlueprint(
            "trashables",
            __name__,
            model=models.Trashable,
            schema=models.Trashable.Schema,
            url_prefix="/trashables/",
            methods={CRUDMethod.POST: public, CRUDMethod.PATCH: public},
        )
    )
    with unit_app.app_context():
        db.create_all()
    client = unit_app.test_client()
    body = {"name": "a", "deleted_at": "2020-01-01T00:00:00Z"}
    created = client.post("/trashables/", json=body)
    assert (created.status_code, created.get_json()["deleted_at"]) == (201, None)
    patched = client.patch(f"/trashables/{created.get_json()['id']}", json=body)
    assert (patched.status_code, patched.get_json()["deleted_at"]) == (200, None)
