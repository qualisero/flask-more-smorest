# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.21.0] - 2027-01-02

Breaking release. See the [migration guide](docs/migration-0.21.rst) for the database changes and
the full list.

### Changed (breaking)

- Tables: `user` is now `users`, `email` is `String(255)`, role rows are unique per user, role and
  domain, domain names are unique, and timestamp defaults are UTC (`DATETIME(6)` on MySQL and MariaDB).
- Passwords and tokens: `password` is now `password_hash`, users need `old_password` only for their
  own password, and tokens without `exp` are refused.
- Roles: nobody changes their own roles or disables or deletes their own account, and role changes
  are checked against the rules of the role rows.
- `set_roles()` leaves `role_names` equal to the given names and changes global rows only; dropping
  a name held in a domain raises a 422.
- Only admins create domains.
- With the default `User` model, an admin can read the account of another admin (it was 403).
- Data access: `delete()` only marks a soft-delete record, and overrides of `get_by`, `save`,
  `update` and `delete` must accept `session=`.
- Schemas: separate Read, Create and Update bodies; relationships only where
  `__schema_relationships__` names them; server-set columns are read-only; generated schemas no
  longer show or accept the stored `token` of a token model.
- Errors: validation errors are problem+json with `errors`, and error texts changed.
- `is_writable` of a permission model is what `can_write()` answers for the current user.
- A caller that is not an admin, or has no login, cannot create an owned record with another user's
  `user_id` (403); override `_can_create` to allow it.
- Framework errors (404, 405, ...) and `abort()` answer problem+json, without `code`.
- `UserCreate` and `UserUpdate` refuse a malformed `email` (422).
- Role names: the new config key `ROLES` lists them. The default is `SUPERADMIN`, `ADMIN` and
  `USER`: set `ROLES` if your project has other role names.
  - `UserCreate` and `UserUpdate` refuse a name that is not in `ROLES`, or not in upper case (422),
    and the OpenAPI document lists the names.
  - A role row refuses a name that is not in `ROLES` (`UnprocessableEntity`), also in code.
  - Registering a blueprint raises `ValueError` when a `role_endpoint` name is not in `ROLES`.
- Routes: `POST` answers 201, `max_page_size` is 100, the health body has no `version`, and
  `as_admin` takes no `roles=`.
- OpenAPI: version 3.1.0, path parameters named `<model>_id`, new security and error entries.

### Added

- `alembic_render_item`, so that Alembic revisions keep `DATETIME(6)`.
- `hash_password`, `check_password` and `last_login_at` on login.
- `role_names`, `set_roles()`, `role_endpoint` and `ROLE_ADMIN`.
- `session=` on the model methods, and `log_slow_queries()`.
- `__schema_relationships__` and `__schema_exclude__`.

### Removed

- `generate_password_hash` and `check_password_hash`.
- The `roles=` argument of `as_admin`.
- The `code`/`status` body of validation errors, and the reason in 403 responses.

### Fixed

- With marshmallow 3, a generated schema loads the value of an enum column. It raised `TypeError`.

## [0.20.4] - 2026-12-31

### Security

- An admin can no longer make themselves superadmin through a route on role rows. The write rule of
  `UserRole` asked whether the caller is a superadmin by reading their roles, and those included
  the row under check. An admin could `PATCH` a plain role of their own to `SUPERADMIN`, and the
  changed row approved its own change. A role of the caller whose name contains `ADMIN` no longer
  counts: the request answers 403. The same request could also move the row, and so make another
  user superadmin. Only projects with a `PATCH` route on role rows are affected, such as a
  `CRUDBlueprint` on `UserRole`. The library ships none.
- Role classes built on `AbstractUserRole` now have the same rules as `UserRole`. They had none:
  with a `POST` route on such a class, any signed-in user could give themselves `SUPERADMIN`.

### Changed

- Inside a request, nobody creates, changes or deletes a role of their own whose name contains
  `ADMIN`, superadmins included. Use code that runs outside a request or under `bypass_perms()`.
  Another superadmin can also do it where the user model lets them read that user, which the
  default `User` does not.
- Inside a request, `save()` on a new role of that kind that was appended to the roles of the
  current user is refused. Saving the user instead, or wrapping the code in `bypass_perms()`,
  works as before.
- Role classes built on `AbstractUserRole`: admins no longer bypass the rules, creating a role
  inside a request needs an admin, and a role is readable by whoever may read its user. With the
  default `User`, that is the user alone for an admin's roles. A class that defines its own
  `_can_write`, `_can_create` and `_can_read` keeps them, and they now apply to admins too.

## [0.20.3] - 2026-12-30

### Security

- `update()` on a permission-aware model now checks write permission before it changes anything.
  It used to set the new values first, so the check in `save()` only saw the record with those
  values. A user who could read a record but not change it could send a value the rule reads, such
  as their own id as the owner, and the `PATCH` was saved. `PATCH` now answers 403 and leaves the
  record untouched. Only models whose `_can_write` reads a field that `PATCH` accepts are affected.
  Confirmed on five versions from 0.10.2 to 0.20.2; treat every earlier version as affected.

### Changed

- `update()` refuses a change that the rule only allows because of the new values. Code that sets
  attributes itself and then calls `save()` is not affected: `save()` checks the record as it is at
  that moment.

## [0.20.2] - 2026-12-29

### Security

- `User.Schema`, the generated schema of a user model, no longer returns the password hash. The field
  is now write-only there, and in every `BaseSchema` for a user model that does not declare it itself.
  `UserSchema` and the default `UserBlueprint` routes never returned it.

## [0.20.1] - 2026-12-29

### Fixed

- Lists no longer offer filters that failed with a 500: relationships (`?roles=`), properties
  (`?is_writable=`) and write-only fields (`?password=`). They now give a 422, and are gone from the
  OpenAPI document.
- `__in` filters on enum fields work. They always gave a 500.
- The documentation listed filters that do not exist, such as `__gt` and `__like`.

### Security

- Write-only fields can no longer be filtered on. A client that could list rows could test guesses
  of a write-only text column.

## [0.20.0] - 2026-12-29

### Added

- `CRUDBlueprint(max_page_size=...)` limits the `page_size` a client may ask for. A larger one, or 0
  (all rows), gives a 422. Without it, nothing changes.

## [0.19.5] - 2026-12-29

### Security

- A disabled user gets a 401 on every request. Before, tokens issued earlier kept working.
- Only another admin can change `is_enabled` through the API. Users could enable or disable themselves.
- To-many relationships, such as `roles`, `settings` and `tokens` of a user, are read-only in generated
  schemas, as to-one relationships already were. A user could take over a role by sending its id.
  Sending such a field now gives a 422. Declare it with `auto_field(dump_only=False)` to accept it.

## [0.19.4] - 2026-12-27

### Fixed

- A value that is out of range or too long for its column gives a 422 instead of a 500.

## [0.19.3] - 2026-12-26

### Fixed

- `RequestHandlers` can be imported from `flask_more_smorest.error`, as its documentation shows.

## [0.19.2] - 2026-12-26

### Fixed

- A check violation on MySQL (error 3819, raised as `OperationalError`) gives a 422 instead of a 500.

## [0.19.1] - 2026-12-26

### Fixed

- MySQL 8.0 foreign-key errors 1216 and 1217 give a 422 and a 409 instead of a 500. The server
  raises them, without detail, when the database user has no privileges on the other table.
- `UTCDateTime` is listed in the API reference.

## [0.19.0] - 2026-12-26

### Added

- **`UTCDateTime`** column type: `DateTime(timezone=True)` that reads and writes aware UTC values.
- **MySQL integrity errors** are translated like the PostgreSQL ones (422 for duplicate,
  null and missing-parent violations, 409 for a restricted delete) instead of a 500. MySQL
  raises check violations as `OperationalError`, so those stay a 500. Servers that report the
  key without its table (MariaDB, MySQL before 8.0.19) give no field.

### Changed

- **`created_at`, `updated_at` and `deleted_at` are aware UTC values on every database** (the API
  prints `+00:00` on MySQL and SQLite too) and their defaults are the current UTC time. Comparing
  them with a naive `datetime` now raises `TypeError`. No migration is needed: migrations keep
  showing `sa.DateTime(timezone=True)`. Rows that MySQL or SQLite stored in non-UTC local time
  are now read as UTC: convert them if your server does not run in UTC. On PostgreSQL, a naive
  `datetime` written to these columns or used in a filter is now read as UTC instead of the
  session time zone, and values are returned with `+00:00` instead of the session's offset. On
  MySQL, rows inserted without the ORM get `created_at` from `now()` in the session time zone:
  set it to UTC.

## [0.18.0] - 2026-12-25

### Added

- **`order_by` parameter** on `CRUDBlueprint.__init__()`: sets the order of INDEX rows
  (anything `Select.order_by` accepts). The primary key is always appended as a tiebreaker.

### Changed

- **`BaseModel.created_at` is now indexed** (`ix_<table>_created_at`), since INDEX routes
  order by it. Downstream projects need a migration for every `BaseModel` table (Alembic
  autogenerate detects it). On large PostgreSQL tables, build the index with
  `CREATE INDEX CONCURRENTLY`: a plain `CREATE INDEX` blocks writes while it runs.

### Fixed

- CRUD INDEX routes now order rows by `created_at`, then primary key (#48). They previously
  paginated with `LIMIT`/`OFFSET` and no `ORDER BY`, so a row could appear on two pages and
  another on none.
- Models that redefine a table with `extend_existing` (custom user models) no longer keep
  the `index=True` index of each replaced column, which made `create_all` fail with
  `index ... already exists`.

## [0.17.0] - 2026-11-21

### Security

- CRUD INDEX routes now apply read permissions: rows for which `can_read()` is false are no
  longer listed. Models can return a SQL criterion from the new `_readable_filter(user)`
  classmethod; `UserOwnershipMixin`, `AbstractUser` and `Domain` ship one. Models
  without it (or subclasses that override `_can_read`) are filtered per row, so a
  `_can_read` that does not handle `user is None` now raises on anonymous public lists.

## [0.16.0] - 2026-11-20

### Added

- Python 3.15 added to the CI test matrix and package classifiers.

### Removed

- Python 3.11 and 3.12 support dropped; the minimum is now Python 3.13.

### Changed

- **Schemas with `Meta.exclude` keep their OpenAPI component name.** The spec name resolver
  previously inlined any schema whose `exclude` set was non-empty, which included class-level
  `Meta.exclude`. It now inlines only instance-level modifiers (`partial=`, `only=`, and
  `exclude=` beyond `Meta.exclude`). Generated clients will see a named type where they
  previously saw a duplicated inline object; projects that worked around this with
  `Meta.fields` whitelists can switch to `Meta.exclude`.
- **marshmallow 3 and 4 are both supported.** Constraints widened to `marshmallow>=3.20,<5`
  and `marshmallow-sqlalchemy>=1.4.2,<2`; CI runs the suite on both majors and the generated
  OpenAPI spec is identical. Note: marshmallow-sqlalchemy 1.6+ requires marshmallow 4.
  Downstream projects moving to marshmallow 4 must add `**kwargs` to `@validates`/hook methods.
- **bcrypt 5 supported.** bcrypt 5 raises instead of silently truncating passwords at 72
  bytes. Passwords longer than 72 bytes are now rejected with 422 at the schema boundary
  (`password`, `old_password`) and `check_password_hash` returns `False` for them. Accounts
  whose password was longer than 72 bytes when hashed under bcrypt 4 can no longer log in with
  it and need a password reset.

### Fixed

- `handle_generic_exception` and `handle_db_exception` no longer raise `TypeError` in debug
  mode when the wrapped exception has more than one argument (e.g. `OSError(errno, strerror)`);
  the 500 body now carries `str(e)`.
- Sphinx docs build with zero warnings; ReadTheDocs and CI now fail on warnings.

### Dependencies

- Lockfile refreshed: SQLAlchemy 2.1, flask-smorest 0.47, marshmallow 4.4,
  marshmallow-sqlalchemy 1.6, bcrypt 5. Dev tooling: pytest 9, pytest-cov 7, pre-commit 4,
  ruff 0.17, Sphinx 9.2, myst-parser 5, sphinx-rtd-theme 3, sphinx-autodoc-typehints 3.17.

## [0.15.1] - 2026-08-30

### Fixed

- **Filter schemas no longer inherit write validators.** `generate_filter_schema` cloned
  base-schema fields together with their `validate=` chain (Regexp, Length, Range, custom
  callables), so filtering by a stored value that predates a newly added write-time rule
  returned 422 and made those rows unreachable (e.g. a legacy `imo` that no longer matches a
  later-added format validator). `_clone_field` now clears `validators` on every cloned filter
  field — equality fields and `__from`/`__to`/`__min`/`__max` variants alike. Filtering by an
  arbitrary value is always safe (it simply matches nothing); field-type coercion still applies,
  and the `page`/`page_size` bounds are unaffected.

## [0.15.0] - 2026-08-27

### Added

- **Structured `IntegrityError` handling.** New `error.integrity` module translates database
  constraint violations into meaningful HTTP responses instead of a raw 500: unique /
  missing-FK-target / not-null / check violations return **422** (`IntegrityConflict`) with the
  standard `errors: {json: {field: [msg]}}` tree; RESTRICT-blocked deletes and exclusion
  violations return **409** (`ResourceInUse`); unparseable errors return a sanitised 500.
  PostgreSQL is parsed from the structured `diag` diagnostics (psycopg2/psycopg3 detected by
  duck-typing, no driver import); SQLite from its message strings, with deterministic
  degradation where SQLite provides no attribution. Column *names* are extracted, never values.
  Foreign-key direction (missing target vs blocked delete) is discriminated on the `DETAIL`
  string with a locale-independent statement-verb fallback, since Postgres provides no
  structured field for it. `RequestHandlers` registers the handler automatically; message copy
  is customisable via `FIELD_TEMPLATES` / `DETAIL_OVERRIDES` / `RESTRICT_TEMPLATE` /
  `EXCLUSION_TEMPLATE`.

### Fixed

- **Database and generic error responses no longer leak internals outside debug/testing.**
  `handle_db_exception` previously put the driver's error text — including the SQL statement
  and every bound parameter value — into the response `detail`, and `handle_generic_exception`
  echoed `str(e)`. Both are now gated on debug/testing mode and return a generic message in
  production. Database errors are also logged (`exception` level, without duplicating the
  driver text in the message) and integrity violations are logged at `warning` as a value-free
  structured summary (kind/table/columns) — full driver detail only at `debug` — since they are
  expected outcomes of user input and must not push request values into production logs.

## [0.14.0] - 2026-08-15

### Fixed

- **POST endpoints now honour `arg_schema`.** `MethodConfig["arg_schema"]` was documented for
  `POST` but only implemented for `PATCH`: the configured input schema was ignored and the
  response schema was used for the request body as well. `arg_schema` now sets the request body
  schema while `schema` stays the response schema. Fields the model does not define, such as the
  invite code in the invite-only signup example, are validated and then dropped rather than passed
  to the model constructor.

- **POST with a plain (non model-bound) schema now creates the resource.** The handler assumed the
  deserialised payload was a model instance, so with a plain `marshmallow.Schema` it wrote a key
  into the payload dict and returned 200 without persisting anything.

- **Performance monitoring settings are resolved per application.** The SQLAlchemy event hooks are
  registered once on the `Engine` class but captured `SQLALCHEMY_SLOW_QUERY_THRESHOLD` and the
  logging flags from whichever app registered first. Later apps silently inherited that
  configuration, and an app that never enabled `SQLALCHEMY_PERFORMANCE_MONITORING` was still
  monitored and still had its queries counted. Each query now reads the configuration of the app
  that issued it.

### Changed

- **`BaseRoleEnum` is now an `enum.StrEnum`** instead of `(str, enum.Enum)`. Comparisons, `.value`
  and JSON serialisation are unchanged, and stored values are unchanged, but `str(role)`,
  f-strings and `%s` now produce `ADMIN` instead of `BaseRoleEnum.ADMIN`. Check any log line, URL
  fragment or template that interpolates a role directly.

- **`ApiException.get_debug_context` is annotated as `DebugContext`**, a recursive alias for the
  JSON-shaped structure it already returned. Runtime behaviour is unchanged.

### Removed

- **Bandit.** It had five configuration sources, three of which were dead, and reported no issues.
  Ruff's `S` ruleset already covers `flask_more_smorest` and `tests` and remains the security lint.

- **mypy.** Pyright is now the only type checker, with `reportMissingParameterType`,
  `reportMissingTypeArgument` and `reportUnnecessaryTypeIgnoreComment` enabled.

- **The Codecov upload step.** It required an account token that this project does not
  have, so every upload failed with `Token required - not valid tokenless upload` while
  `fail_ci_if_error: false` hid it. Coverage is still reported in the CI test log.

- **The `stubs/` tree.** The package ships `py.typed` and the stubs were never shipped, never
  consulted (`stubPath` pointed at a directory that does not exist) and had drifted from the
  source they duplicated.

## [0.13.1] - 2026-08-12

### Fixed

- **`generate_filter_schema` no longer inherits `Meta.fields` / `Meta.exclude` from the
  response schema.** When a response schema used a `Meta.fields` allowlist, the generated filter
  schema silently dropped `page`, `page_size` and `nulls_match`, causing those endpoints to reject
  `page_size` with 422 and to stop advertising pagination controls in the OpenAPI spec. The filter
  schema now states its own field set explicitly, overriding `fields`, `additional` and `exclude`
  inherited from the response `Meta`.

## [0.13.0] - 2026-07-21

### Added

- **`nulls_match` query parameter** on all auto-generated index filter schemas:
  When `nulls_match=true`, every produced filter condition is widened to
  `(condition OR column IS NULL)`, so records with a null value in that column
  are treated as matching candidates. Applies uniformly to equality, `__from`/
  `__to`, and `__min`/`__max` filters. Default `false` preserves exact
  pre-existing behaviour.

## [0.12.0] - 2026-03-15

### Added

- **`default_page_size` parameter** on `CRUDBlueprint.__init__()`:
  Controls the default page size for INDEX endpoints (default: 20).
  Set to `None` to disable pagination entirely on a blueprint.

- **`page_size=0` means "return all"**: Requesting `page_size=0` in query
  parameters now returns all results without limit/offset. Previously
  rejected as invalid.

### Changed

- Default page size changed from 10 to 20.
- Marshmallow `page_size` validator now allows `min=0` (was `min=1`).

### Fixed

- Error handler registration in `Api.init_app()` now properly catches
  `ApiException` subclasses (`ForbiddenError`, `UnauthorizedError`, etc.)
  and returns structured HTTP error responses instead of falling through
  to Flask's default 500 handler.

## [0.11.0] - 2026-02-23

### Added

- **`strip_suffixes()` for class name normalisation** (`blueprint_operationid`):
  Strips `View`, `MethodView`, `Index`, `List`, `Collection`, `V1`/`V2` etc.
  from class names before building the operationId. `UserListView` on `GET /users/`
  → `listUsers` (instead of `listUserListView`).

- **Inflect-based pluralisation** (`blueprint_operationid`):
  Collection endpoints (trailing-slash or `many=True`) now produce properly pluralised
  operationIds (`listUsers`, `listProjects`, `listNews`).  Handles irregular plurals,
  already-plural words, and compound `FooByBar` names
  (`AppointmentByRef` → `listAppointmentsByRef`).  Adds `inflect ≥ 7.5` as a runtime
  dependency.

- **`many=True` collection detection** (`blueprint_operationid`):
  A GET endpoint whose `@bp.response()` decorator carries a schema with `many=True` is
  now treated as a collection endpoint (`listXxx`) even when the path has no trailing
  slash.

- **`operation_id`, `operation_id_prefix`, `operation_id_suffix` on `route()`**:
  Three new keyword arguments allow per-route customisation:
  - `operation_id="myId"` — explicit full operationId for a function-based route.
  - `operation_id_prefix="_deprecated_"` — prefix prepended to every auto-generated
    operationId on a MethodView (useful for deprecation markers).
  - `operation_id_suffix="_v2"` — suffix appended to every auto-generated operationId
    on a MethodView (useful for API versioning).

### Changed
- **`BlueprintOperationIdMixin` architecture** (`blueprint_operationid`):
  operationId injection is now performed inside the `_store_endpoint_docs` hook (after
  all decorators have accumulated their metadata) rather than via `self.doc()` at
  decoration time.  This makes the injection order-independent with respect to other
  Flask-Smorest decorators and enables per-rule customisation for the same MethodView
  registered at multiple routes.

### Breaking Changes
- **`PUT` now maps to `"set"` prefix** in `HTTP_METHOD_OPERATION_MAP` (was `"replace"`).
  A `PUT /item/<id>` endpoint on `class Item(MethodView)` now generates `setItem`
  instead of `replaceItem`.  Update any code that relied on the old `replace` prefix.

## [0.10.0] - 2026-01-26

### Added
- **User Registry System**: Centralized registry for user model registration
  - `init_fms(user, role, token, domain, setting)` - Single entry point for model registration
  - `get_user_model()`, `get_role_model()`, `get_token_model()`, `get_domain_model()`, `get_setting_model()` - Runtime model access
