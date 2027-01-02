CRUD Blueprints
===============

Flask-More-Smorest's ``CRUDBlueprint`` automatically generates RESTful endpoints for your SQLAlchemy models with minimal configuration.

Basic Usage
-----------

Create a CRUD blueprint by specifying a model and schema:

.. code-block:: python

   from flask_more_smorest import BaseModel, CRUDBlueprint
   from flask_more_smorest.sqla import db
   from sqlalchemy.orm import Mapped, mapped_column

   class Product(BaseModel):
       name: Mapped[str] = mapped_column(db.String(100))
       price: Mapped[float] = mapped_column(db.Float)

   products = CRUDBlueprint(
       "products",                 # Blueprint name
       __name__,                   # Import name
       model=Product,              # Use class (preferred)
       schema=Product.Schema,      # Auto-generated schema
       url_prefix="/api/products/",
   )

This creates five endpoints:

- ``GET /api/products/`` - List all products (INDEX)
- ``POST /api/products/`` - Create a new product (POST)
- ``GET /api/products/<id>`` - Get a specific product (GET)
- ``PATCH /api/products/<id>`` - Update a product (PATCH)
- ``DELETE /api/products/<id>`` - Delete a product (DELETE)

Configuration Options
---------------------

Model and Schema Resolution
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

**Preferred: Use model classes directly**

.. code-block:: python

   from myapp.models import Product

   products = CRUDBlueprint(
       "products",
       __name__,
       model=Product,           # Use class (preferred)
       schema=Product.Schema,   # Auto-generated schema
   )

**Alternative: String references**

Models and schemas can also be specified as strings (resolved from default import paths):

.. code-block:: python

   CRUDBlueprint(
       "products",
       __name__,
       model="Product",        # Resolves to models.Product
       schema="ProductSchema", # Resolves to schemas.ProductSchema
   )

   # With custom import paths:
   CRUDBlueprint(
       "products",
       __name__,
       model="Product",
       schema="ProductSchema",
       model_import_name="myapp.resources.models",
       schema_import_name="myapp.resources.schemas",
   )

Controlling Methods
^^^^^^^^^^^^^^^^^^^

By default, all CRUD methods are enabled. Control which endpoints are created:

**Enable only specific methods:**

.. code-block:: python

   from flask_more_smorest.crud.crud_blueprint import CRUDMethod

   # Read-only endpoints
   read_only = CRUDBlueprint(
       "products",
       __name__,
       model=Product,
       schema=Product.Schema,
       methods=[CRUDMethod.INDEX, CRUDMethod.GET],
   )

**Disable specific methods:**

.. code-block:: python

   # All except delete
   no_delete = CRUDBlueprint(
       "products",
       __name__,
       model=Product,
       schema=Product.Schema,
       skip_methods=[CRUDMethod.DELETE],
   )

**Advanced: Configure methods individually:**

.. code-block:: python

   from myapp.schemas import ProductCreateSchema

   advanced = CRUDBlueprint(
       "products",
       __name__,
       model="Critter",
       schema="CritterSchema",
       methods={
           CRUDMethod.POST: {"schema": "UserWriteSchema"},   # Custom schema
           CRUDMethod.DELETE: {"admin_only": True},          # Admin-only
           CRUDMethod.PATCH: False,                          # Disable
           # INDEX and GET not specified, so enabled with defaults
       },
   )

**When using a dict, all methods are enabled by default.** Specify ``False`` to disable a method.

Available methods:

- ``CRUDMethod.INDEX`` - List resources (``GET /resource/``)
- ``CRUDMethod.GET`` - Get single resource (``GET /resource/<id>``)
- ``CRUDMethod.POST`` - Create resource (``POST /resource/``)
- ``CRUDMethod.PATCH`` - Update resource (``PATCH /resource/<id>``)
- ``CRUDMethod.DELETE`` - Delete resource (``DELETE /resource/<id>``)

Custom Resource ID
^^^^^^^^^^^^^^^^^^

By default, resources are accessed by ``id``. You can customize this:

.. code-block:: python

   users = CRUDBlueprint(
       "critters",
       __name__,
       model="Critter",
       schema="CritterSchema",
       res_id="username",           # Field name on model
       res_id_param="user_name",    # Parameter name in URL
   )

   # Creates URLs like: /api/users/<user_name>

Without ``res_id_param``, the URL parameter is named after the model: ``<article_id>``.

Request and Response Bodies
---------------------------

Each route uses a schema derived from the blueprint's ``schema``:

- **Read** (responses): all fields but the write-only ones.
- **Create** (``POST``): all fields but the read-only ones. ``POST`` answers 201.
- **Update** (``PATCH``): as Create, every field optional, without create-only defaults.

Write bodies ignore read-only fields, so a ``GET`` body can be sent back. Unknown fields give a 422.

Generated schemas hold columns only. Name the relationships to add to the responses, read-only and
one level deep:

.. code-block:: python

   class Article(BaseModel):
       __schema_relationships__ = ("comments",)

Rows that the caller may not read are left out.

``DELETE`` on a model with ``soft_delete()`` (such as ``SoftDeleteMixin``) only sets
``deleted_at``. The list and ``GET`` routes then leave the record out.

Query Filtering
---------------

CRUD INDEX endpoints automatically support advanced filtering:

Field Equality
^^^^^^^^^^^^^^

.. code-block:: bash

   GET /api/users/?username=john&is_enabled=true

Date Range Filtering
^^^^^^^^^^^^^^^^^^^^

.. code-block:: bash

   # From date
   GET /api/users/?created_at__from=2024-01-01

   # To date
   GET /api/users/?created_at__to=2024-12-31

   # Range
   GET /api/users/?created_at__from=2024-01-01&created_at__to=2024-12-31

Numeric Filtering
^^^^^^^^^^^^^^^^^

.. code-block:: bash

   # Greater than or equal
   GET /api/users/?age__min=21

   # Less than or equal
   GET /api/users/?age__max=60

Enum Filtering
^^^^^^^^^^^^^^

.. code-block:: bash

   # Any of several values
   GET /api/articles/?status__in=DRAFT&status__in=PUBLISHED

Boolean Filtering
^^^^^^^^^^^^^^^^^

.. code-block:: bash

   GET /api/users/?is_enabled=true

Only columns of the model can be filtered on. Relationships, properties such as ``is_writable``,
and write-only fields such as ``password`` give a 422, like any unknown parameter.

Pagination
----------

INDEX endpoints support automatic pagination:

.. code-block:: bash

   # Default page 1, page_size from default_page_size (20 unless set)
   GET /api/users/

   # Specific page
   GET /api/users/?page=2

   # Custom page size
   GET /api/users/?page=1&page_size=50

   # Combine with filters
   GET /api/users/?page=2&page_size=10&is_enabled=true

The body is a plain list. The ``X-Pagination`` response header holds the totals, as JSON:

.. code-block:: text

   X-Pagination: {"total": 47, "total_pages": 5, "first_page": 1, "last_page": 5, "page": 2, "previous_page": 1, "next_page": 3}

``max_page_size`` defaults to 100: a larger ``page_size``, or 0 (all rows), gives a 422.
Pass another value to move the maximum, or ``max_page_size=None`` to remove it, which also
lets ``page_size=0`` return every row.

.. code-block:: python

   products = CRUDBlueprint("products", __name__, model=Product, schema=Product.Schema, max_page_size=500)

Rows are ordered by ``created_at``, then by primary key, so pages never overlap.
Pass ``order_by`` to change the order; the primary key is still appended as a tiebreaker:

.. code-block:: python

   products = CRUDBlueprint(
       "products",
       __name__,
       model=Product,
       schema=Product.Schema,
       order_by=[Product.name],
   )

Custom Schemas
--------------

Use different schemas for different operations:

.. code-block:: python

   users = CRUDBlueprint(
       "critters",
       __name__,
       model="Critter",
       schema="CritterSchema",  # Default schema for most operations
       methods={
           CRUDMethod.INDEX: {"schema": "UserListSchema"},    # List view
           CRUDMethod.GET: {"schema": "UserDetailSchema"},    # Detail view
           CRUDMethod.POST: {
               "schema": "UserCreateSchema",                  # Creation response
               "arg_schema": "UserSignupSchema",              # Creation input
           },
           CRUDMethod.PATCH: {
               "schema": "UserUpdateSchema",                  # Update response
               "arg_schema": "UserUpdateArgsSchema",          # Update input
           },
       },
   )

``arg_schema`` sets the request body schema for ``POST`` and ``PATCH``, while
``schema`` stays the response schema. It is meant for input shapes that differ
from the model, such as an invite code or a password confirmation: fields the
model does not define are validated and then dropped before the resource is
created.

``INDEX`` ignores ``arg_schema``. Its query parameters are generated from
``schema`` by ``generate_filter_schema``, which adds the ``__from``, ``__to``,
``__min``, ``__max`` and ``__in`` suffixes and injects ``page`` and
``page_size``. Honouring ``arg_schema`` there would either bypass that
generation, losing the suffixes, or feed it through the generator, which is
inconsistent with ``PATCH``. That choice is deferred until a use case settles
it.

Admin-Only Endpoints
--------------------

Mark specific endpoints as admin-only:

.. code-block:: python

   from flask_more_smorest.perms import CRUDBlueprint

   users = CRUDBlueprint(
       "critters",
       __name__,
       model="Critter",
       schema="CritterSchema",
       methods={
           CRUDMethod.DELETE: {"admin_only": True},
           CRUDMethod.PATCH: {"admin_only": True},
       },
   )

**Note:** Your blueprint must inherit from ``PermsBlueprintMixin`` (which ``flask_more_smorest.perms.CRUDBlueprint`` does) for this to work.

Nested Resources
----------------

Create nested resource routes:

.. code-block:: python

   # Parent resource
   users = CRUDBlueprint(
       "critters",
       __name__,
       model="Critter",
       schema="CritterSchema",
       url_prefix="/api/users/",
   )

   # Nested resource
   user_posts = CRUDBlueprint(
       "user_posts",
       __name__,
       model="Post",
       schema="PostSchema",
       url_prefix="/api/users/<uuid:user_id>/posts/",
   )

This creates URLs like:

- ``GET /api/users/<user_id>/posts/`` - List user's posts
- ``POST /api/users/<user_id>/posts/`` - Create post for user
- ``GET /api/users/<user_id>/posts/<id>`` - Get specific post

The ``user_id`` from the URL is automatically passed to queries as a filter.

Custom Endpoints
----------------

Add custom endpoints to your CRUD blueprint:

.. code-block:: python

   users = CRUDBlueprint(
       "critters",
       __name__,
       model="Critter",
       schema="CritterSchema",
   )

   @users.route("/stats/")
   def user_stats():
       """Custom endpoint: /api/users/stats/"""
       return {
           "total": User.query.count(),
           "enabled": User.query.filter_by(is_enabled=True).count(),
       }

   @users.route("/<uuid:user_id>/activate/", methods=["POST"])
   @users.response(200, CritterSchema)
   def activate_user(user_id):
       """Custom endpoint: POST /api/users/<user_id>/activate/"""
       user = User.get_by_or_404(id=user_id)
       user.update(is_enabled=True)
       return user

Public Endpoints
----------------

Mark endpoints as public (no authentication required):

.. code-block:: python

   from flask_more_smorest.perms import CRUDBlueprint

   articles = CRUDBlueprint(
       "articles",
       __name__,
       model="Article",
       schema="ArticleSchema",
   )

   @articles.public_endpoint
   @articles.route("/featured/")
   def featured_articles():
       """Public endpoint - no auth required"""
       return Article.query.filter_by(featured=True).all()

Operation IDs
-------------

CRUD endpoints automatically generate OpenAPI operation IDs:

- ``INDEX`` → ``list{ModelName}`` (e.g., ``listUser``)
- ``GET`` → ``get{ModelName}`` (e.g., ``getUser``)
- ``POST`` → ``create{ModelName}`` (e.g., ``createUser``)
- ``PATCH`` → ``update{ModelName}`` (e.g., ``updateUser``)
- ``DELETE`` → ``delete{ModelName}`` (e.g., ``deleteUser``)

These IDs are useful for client code generation and API documentation.

Example: Complete CRUD Blueprint
---------------------------------

Here's a comprehensive example:

.. code-block:: python

   from flask import Flask
   from flask_more_smorest import init_db
   from flask_more_smorest.perms import Api, CRUDBlueprint
   from flask_more_smorest.crud.crud_blueprint import CRUDMethod

   app = Flask(__name__)
   app.config.update(
       API_TITLE="Blog API",
       API_VERSION="v1",
       OPENAPI_VERSION="3.0.2",
       SQLALCHEMY_DATABASE_URI="sqlite:///blog.db",
       SECRET_KEY="secret",
       JWT_SECRET_KEY="jwt-secret",
   )

   init_db(app)
   api = Api(app)

   # Articles CRUD with custom configuration
   articles = CRUDBlueprint(
       "articles",
       __name__,
       model="Article",
       schema="ArticleSchema",
       url_prefix="/api/articles/",
       methods={
           # List uses summary schema
           CRUDMethod.INDEX: {"schema": "ArticleSummarySchema"},
           # Detail uses full schema
           CRUDMethod.GET: {"schema": "ArticleDetailSchema"},
           # Create requires write schema
           CRUDMethod.POST: {"schema": "ArticleWriteSchema"},
           # Update requires write schema for input
           CRUDMethod.PATCH: {
               "schema": "ArticleDetailSchema",
               "arg_schema": "ArticleWriteSchema",
           },
           # Only admins can delete
           CRUDMethod.DELETE: {"admin_only": True},
       },
   )

   @articles.public_endpoint
   @articles.route("/published/")
   @articles.response(200, ArticleSummarySchema(many=True))
   def published_articles():
       """List published articles - public endpoint"""
       return Article.query.filter_by(published=True).all()

   api.register_blueprint(articles)

Next Steps
----------

- Learn about :doc:`permissions` for access control
- See :doc:`getting-started` for basic setup
- Check the :doc:`api` reference for detailed documentation
