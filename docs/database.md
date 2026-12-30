# Halalify database

The PostgreSQL database has 15 tables:

- **6 are ours**, defined in [accounts/models.py](../backend/accounts/models.py) and [products/models.py](../backend/products/models.py).
- **9 are created by Django** for permissions, the admin site, sessions and migrations.

When a model changes, update this file in the same commit.

## How to read the diagrams

| Symbol | Meaning |
|---|---|
| `PK` | Primary key: the column that identifies each row |
| `FK` | Foreign key: the column holds the `id` of a row in another table |
| `UK` | Unique key: no two rows can have the same value |
| `\|\|` | Exactly one |
| `\|o` | Zero or one |
| `o{` | Zero or more |
| Solid line | A real foreign key in the database |
| Dashed line | A link made only in code, with no foreign key |

Every column is required unless it is marked "nullable". Text columns marked "can be empty" store an empty string, not `NULL`.

## Our tables

```mermaid
erDiagram
    accounts_user ||--o{ accounts_scan : "makes"
    products_product ||--o{ accounts_scan : "is scanned in"
    products_product ||--o{ products_productingredient : "contains"
    products_ingredient ||--o{ products_productingredient : "appears in"
    products_certification }o..o{ products_product : "matched by brand name"

    accounts_user {
        bigint id PK
        varchar(255) apple_user_id UK "ID from Sign in with Apple"
        varchar(254) email "can be empty"
        varchar(128) password "always unusable, login is through Apple"
        timestamptz last_login "nullable"
        boolean is_active
        boolean is_staff "can open the admin site"
        boolean is_superuser "has every permission"
        timestamptz created_at
    }

    accounts_scan {
        bigint id PK
        bigint user_id FK "accounts_user.id"
        bigint product_id FK "products_product.id"
        timestamptz scanned_at
    }

    products_product {
        bigint id PK
        varchar(50) barcode UK "how the app looks products up"
        varchar(500) name
        varchar(255) brand "can be empty"
        text ingredients_text "raw label text, can be empty"
        varchar(255) off_id "Open Food Facts ID, can be empty"
        timestamptz created_at
        timestamptz updated_at
    }

    products_productingredient {
        bigint id PK
        bigint product_id FK "products_product.id"
        bigint ingredient_id FK "products_ingredient.id"
    }

    products_ingredient {
        bigint id PK
        varchar(255) name UK
        varchar(20) e_number "can be empty"
        jsonb aliases "list of other names"
        varchar(10) category "haram, halal or doubtful"
        text reason "why it has this category"
        timestamptz created_at
        timestamptz updated_at
    }

    products_certification {
        bigint id PK
        varchar(255) brand "unique with certifying_body"
        varchar(10) certifying_body "IFANCA, HMS, HFSAA, JAKIM or OTHER"
        boolean certified
        varchar(200) source_url "can be empty"
        text notes "can be empty"
        timestamptz created_at
        timestamptz updated_at
    }
```

### What each table is for

| Table | One row is |
|---|---|
| `accounts_user` | A person who signed in with Apple |
| `accounts_scan` | One scan of one product by one user (their history) |
| `products_product` | A product imported from Open Food Facts |
| `products_ingredient` | An ingredient we have classified, with the reason |
| `products_productingredient` | A link between one product and one ingredient |
| `products_certification` | One certifying body's decision about one brand |

### Relationships

| From | To | Type | Foreign key | When the "From" row is deleted |
|---|---|---|---|---|
| `accounts_user` | `accounts_scan` | One to many | `accounts_scan.user_id` | The user's scans are deleted too |
| `products_product` | `accounts_scan` | One to many | `accounts_scan.product_id` | Blocked while the product has scans |
| `products_product` | `products_productingredient` | One to many | `products_productingredient.product_id` | Its links are deleted too |
| `products_ingredient` | `products_productingredient` | One to many | `products_productingredient.ingredient_id` | Its links are deleted too |
| `products_product` | `products_ingredient` | Many to many | Through `products_productingredient` | Only the links are deleted |
| `products_certification` | `products_product` | Many to many | None, matched by `brand` | Products are not changed |

Django applies these delete rules, not PostgreSQL. In a `psql` prompt, deleting a row that other rows point to fails instead.

### Rules across two columns

- `products_productingredient`: a product can list the same ingredient only once (`product_id` + `ingredient_id`).
- `products_certification`: a brand can have only one row per certifying body (`brand` + `certifying_body`).

### Good to know

- **Verdicts are not stored.** [classifier.py](../backend/products/classifier.py) works out the verdict on every lookup from `products_product` (`ingredients_text`, `name` and `brand`), `products_ingredient` and `products_certification`.
- **A Halal ingredient's names must match the whole ingredient.** Haram and Doubtful names can match anywhere in it, as whole words. [spec.md](spec.md) section 3 has all the matching rules.
- **An alias ending in `*` matches any word that starts with it.** `schwein*` matches "Schweinegelatine". Use it only when every such word means the same thing: `porcin*` would also match porcini mushrooms.
- **`products_productingredient` is not used yet.** The table exists, but no code reads or writes it.
- **Certifications match on brand name only.** The comparison ignores upper and lower case, but any other spelling difference means no match.

## Django's tables

Django manages these tables, so we never edit them by hand. `accounts_user` is ours and is repeated here, with only its key, to show how the two groups connect.

```mermaid
erDiagram
    accounts_user ||--o{ accounts_user_groups : "belongs to"
    auth_group ||--o{ accounts_user_groups : "has members"
    accounts_user ||--o{ accounts_user_user_permissions : "is given"
    auth_permission ||--o{ accounts_user_user_permissions : "given to users"
    auth_group ||--o{ auth_group_permissions : "is given"
    auth_permission ||--o{ auth_group_permissions : "given to groups"
    django_content_type ||--o{ auth_permission : "is protected by"
    accounts_user ||--o{ django_admin_log : "performs"
    django_content_type |o--o{ django_admin_log : "is the subject of"

    accounts_user {
        bigint id PK
    }

    accounts_user_groups {
        bigint id PK
        bigint user_id FK "accounts_user.id"
        integer group_id FK "auth_group.id"
    }

    accounts_user_user_permissions {
        bigint id PK
        bigint user_id FK "accounts_user.id"
        integer permission_id FK "auth_permission.id"
    }

    auth_group {
        integer id PK
        varchar(150) name UK
    }

    auth_group_permissions {
        bigint id PK
        integer group_id FK "auth_group.id"
        integer permission_id FK "auth_permission.id"
    }

    auth_permission {
        integer id PK
        varchar(255) name
        integer content_type_id FK "django_content_type.id"
        varchar(100) codename "unique with content_type_id"
    }

    django_content_type {
        integer id PK
        varchar(100) app_label "unique with model"
        varchar(100) model
    }

    django_admin_log {
        integer id PK
        timestamptz action_time
        text object_id "nullable"
        varchar(200) object_repr
        smallint action_flag "1 add, 2 change, 3 delete"
        text change_message
        integer content_type_id FK "django_content_type.id, nullable"
        bigint user_id FK "accounts_user.id"
    }

    django_session {
        varchar(40) session_key PK
        text session_data
        timestamptz expire_date
    }

    django_migrations {
        bigint id PK
        varchar(255) app
        varchar(255) name
        timestamptz applied
    }
```

### What each table is for

| Table | One row is |
|---|---|
| `auth_group` | A named group of users |
| `auth_permission` | One permission, such as "can add product" |
| `accounts_user_groups` | A link between one user and one group |
| `accounts_user_user_permissions` | A link between one user and one permission |
| `auth_group_permissions` | A link between one group and one permission |
| `django_content_type` | One model that Django knows about |
| `django_admin_log` | One change made in the admin site |
| `django_session` | One browser session, used by the admin site |
| `django_migrations` | One migration that has been applied |

### Relationships

| From | To | Type | Foreign key |
|---|---|---|---|
| `accounts_user` | `auth_group` | Many to many | Through `accounts_user_groups` |
| `accounts_user` | `auth_permission` | Many to many | Through `accounts_user_user_permissions` |
| `auth_group` | `auth_permission` | Many to many | Through `auth_group_permissions` |
| `django_content_type` | `auth_permission` | One to many | `auth_permission.content_type_id` |
| `accounts_user` | `django_admin_log` | One to many | `django_admin_log.user_id` |
| `django_content_type` | `django_admin_log` | One to many, optional | `django_admin_log.content_type_id` |

Each of the three linking tables allows a given pair only once. `django_session` and `django_migrations` have no relationships.
