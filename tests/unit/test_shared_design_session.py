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
from flask_more_smorest.error.exceptions import NotFoundError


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
