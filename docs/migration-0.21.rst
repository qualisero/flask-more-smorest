Migrating to 0.21
=================

0.21 is a breaking release. Change the database with an Alembic revision first, then go through
:ref:`what-changed-0-21`. Back up the database before you run it.

Database
--------

The examples assume the default table names and these imports:

.. code-block:: python

   import sqlalchemy as sa
   from alembic import op
   from sqlalchemy.dialects import mysql

Write the revision by hand: autogenerate sees a rename as a drop and a create, which loses data.
On SQLite, make the column changes inside ``op.batch_alter_table``.

1. Rename the user table. Foreign keys follow on PostgreSQL and MariaDB.

   .. code-block:: python

      op.rename_table("user", "users")

2. Rename the password column and make it text.

   .. code-block:: python

      op.alter_column(
          "users",
          "password",
          new_column_name="password_hash",
          type_=sa.String(255),
          existing_type=sa.LargeBinary(128),
          existing_nullable=True,
          postgresql_using="convert_from(password, 'UTF8')",
      )

   .. warning::

      On PostgreSQL, keep ``postgresql_using``. A plain cast from ``bytea`` to text corrupts every
      hash, and nobody can log in afterwards.

3. Widen the email column.

   .. code-block:: python

      op.alter_column(
          "users", "email", type_=sa.String(255), existing_type=sa.String(128), existing_nullable=False
      )

4. Move the timestamp defaults to UTC. For each model table ``t``, for ``created_at`` and
   ``updated_at``:

   .. code-block:: python

      # PostgreSQL
      op.alter_column(t, "created_at", server_default=sa.text("CURRENT_TIMESTAMP"))

   On PostgreSQL, also turn the other datetime columns into ``timestamptz``: ``expires_at`` and
   ``revoked_at`` of ``token``, ``last_login_at`` and ``email_verified_at`` of ``users``, and any
   ``deleted_at``:

   .. code-block:: python

      for t, c in [
          ("token", "expires_at"),
          ("token", "revoked_at"),
          ("users", "last_login_at"),
          ("users", "email_verified_at"),
      ]:
          op.alter_column(
              t,
              c,
              type_=sa.DateTime(timezone=True),
              existing_type=sa.DateTime(),
              existing_nullable=True,
              postgresql_using=f"{c} AT TIME ZONE 'UTC'",
          )

   .. code-block:: python

      # MySQL and MariaDB
      op.alter_column(
          t,
          "created_at",
          type_=mysql.DATETIME(fsp=6),
          server_default=sa.text("(UTC_TIMESTAMP(6))"),
          existing_type=sa.DateTime(),
          existing_nullable=False,
      )

   On MySQL and MariaDB, also change the type of ``deleted_at``, ``last_login_at``,
   ``email_verified_at`` and the token columns ``expires_at`` and ``revoked_at`` to
   ``mysql.DATETIME(fsp=6)``, without a default. Give ``existing_type`` and each column's own
   ``existing_nullable``: without it, MySQL makes the column nullable.

5. Make role rows unique. Remove duplicates first.

   .. code-block:: sql

      -- PostgreSQL
      DELETE FROM user_role a USING user_role b WHERE a.user_id = b.user_id AND a.role = b.role AND a.domain_id IS NOT DISTINCT FROM b.domain_id AND a.id > b.id;

      -- MySQL and MariaDB
      DELETE a FROM user_role a JOIN user_role b ON a.user_id = b.user_id AND a.role = b.role AND a.domain_id <=> b.domain_id AND a.id > b.id;

   .. code-block:: python

      op.create_unique_constraint(
          "uq_user_role_user_id_role_domain_id", "user_role", ["user_id", "role", "domain_id"]
      )

6. Make domain names unique. Rename or remove duplicate names first: this query lists them.

   .. code-block:: sql

      SELECT name FROM domain GROUP BY name HAVING COUNT(*) > 1;

   .. code-block:: python

      op.create_unique_constraint("uq_domain_name", "domain", ["name"])

7. In an existing ``env.py``, add the render hook, so that later revisions keep ``DATETIME(6)``:

   .. code-block:: python

      from flask_more_smorest import alembic_render_item

      context.configure(..., render_item=alembic_render_item)

.. _what-changed-0-21:

What changed
------------

Tables and columns
~~~~~~~~~~~~~~~~~~

- The user table is ``users``, not ``user``. Point your foreign keys at ``users.id``.
- ``User.password`` (bytes) is now ``User.password_hash`` (``String(255)``).
- ``email`` is ``String(255)``.
- A user has at most one role row per ``role`` and ``domain_id``.
- Domain names are unique.
- Server-side timestamp defaults are UTC. Datetime columns are ``DATETIME(6)`` on MySQL and MariaDB.
- Datetime columns are timestamptz on PostgreSQL.

Passwords, login and tokens
~~~~~~~~~~~~~~~~~~~~~~~~~~~

- The two ``*_password_hash`` helpers of ``flask_more_smorest.utils`` are now ``hash_password`` and
  ``check_password``.
- ``old_password`` is required only when users change their own password. An admin resets another
  user's password without it.
- A token without ``exp`` (``JWT_ACCESS_TOKEN_EXPIRES=False``) is refused.
- Every JWT error answers ``Missing or invalid token.``.
- Generated model schemas have no ``password`` field; only ``UserSchema`` declares it. A write-only
  column is neither input nor output of a generated schema.
- ``User.update()`` refuses ``password_hash``.
- ``__schema_exclude__`` names the columns a generated schema neither accepts nor returns. The stored
  ``token`` of a token model is one of them.

Roles and accounts
~~~~~~~~~~~~~~~~~~

- Nobody changes their own roles, enables or disables their own account, or deletes their own
  account through the user methods or routes.
- ``set_roles()``, and so ``roles`` in a user body, is checked against the create and delete rules
  of each role row. It changes global rows only; dropping a name held in a domain gives a 422.
- The config key ``ROLES`` lists the role names. The default is ``SUPERADMIN``, ``ADMIN`` and
  ``USER``. Set ``ROLES`` if your project has other role names (see :doc:`configuration`):

  - ``roles`` in a user body holds only these names, in upper case; another name gives a 422.
  - A role row refuses another name with ``UnprocessableEntity``, also in code, seeds and tests.
    Rows already in the database are not checked.
  - Registering a blueprint raises ``ValueError`` when a ``role_endpoint`` name is not in the list.
- Only admins create domains.
- With the default ``User`` model, an admin can read the account of another admin (it was 403).

Wire format
~~~~~~~~~~~

- ``is_writable`` of a permission model is what ``can_write()`` answers for the current user.
- A caller that is not an admin, or has no login, cannot create an owned record with another user's
  ``user_id`` (403); override ``_can_create`` to allow it.
- Framework errors and ``abort()`` answer problem+json, without ``code``.
- ``UserCreate`` and ``UserUpdate`` refuse a malformed ``email`` (422).

Sessions and soft delete
~~~~~~~~~~~~~~~~~~~~~~~~

- Overrides of ``get_by``, ``save``, ``update`` or ``delete`` must accept ``session=``.
  ``session`` can no longer be used as a field name in ``get_by`` or ``update``, nor ``options``
  in ``get_by``.
- ``delete()`` and ``DELETE`` routes only mark a record that has ``soft_delete()``. Lists, ``get_by``
  and ``GET`` then leave it out. It runs the write check and the update hooks, not the delete hooks,
  and does not cascade. Its unique values, such as the email, stay taken. To remove the row, use
  ``db.session.delete()``, which skips permission checks and hooks.
- ``update()`` accepts only mapped attributes and properties with a setter.
- A refused ``save()``, ``update()`` or ``delete()`` rolls the session back.

Schemas
~~~~~~~

- CRUD routes derive Read, Create and Update schemas from the model's schema. Write bodies ignore
  read-only fields, so a ``GET`` body can be sent back; unknown fields give a 422.
- The ``deleted_at``, ``last_login_at`` and ``email_verified_at`` columns of the library are
  read-only.
- Generated schemas hold columns only. Name the relationships to show in
  ``__schema_relationships__``.
- String fields refuse the NUL character.

Errors
~~~~~~

- Validation errors are ``application/problem+json`` with ``errors``, in place of the
  ``code``/``status`` body.
- Error texts changed and end with a full stop. A 403 body no longer gives the reason or
  ``user_id``; its fields are ``operation``, ``resource_type`` and ``resource_id``.
- A 500 says ``An internal error occurred.``.

Routes and testing
~~~~~~~~~~~~~~~~~~

- ``POST`` on a CRUD route answers 201.
- ``max_page_size`` defaults to 100. A ``default_page_size`` above it needs its own
  ``max_page_size``, or the blueprint raises ``ValueError``.
- The health body is ``status``, ``database`` (``connected`` or ``disconnected``) and
  ``timestamp``. ``version`` is gone.
- ``as_admin(client, user)`` no longer takes ``roles=``: give the user the admin role first.

OpenAPI
~~~~~~~

- The document is version 3.1.0 by default.
- The path parameter of a CRUD route is named after the model: ``<model>_id``. Pass
  ``res_id_param`` to choose another name.
- Each operation lists only the 422 and default error responses; protected ones list
  ``bearerAuth``, in place of the global ``jwt`` security. Regenerate API clients.
