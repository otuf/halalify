# Halalify API

The backend has four endpoints for the iOS app. Locally, they all start with `http://localhost:8000/api/`.

When an endpoint changes, update this file in the same commit. [database.md](database.md) describes the tables named here.

## Overview

| Endpoint | What it is for | Login needed | Limit per minute |
|---|---|---|---|
| `GET /api/products/{barcode}/` | Look up a product and get its verdict | No | 20 per IP address, or 100 per user when logged in |
| `POST /api/auth/apple/` | Log in with Apple and get our tokens | No | 5 per IP address |
| `POST /api/scans/` | Save a scan to the user's history | Yes | 30 per user |
| `GET /api/scans/history/` | List the user's past scans | Yes | 60 per user |

```mermaid
flowchart LR
    app(["iOS app"])

    subgraph open["No login needed"]
        lookup["GET /api/products/{barcode}/<br/>Look up a product's verdict"]
        login["POST /api/auth/apple/<br/>Log in with Apple"]
    end

    subgraph private["Login needed"]
        save["POST /api/scans/<br/>Save a scan"]
        history["GET /api/scans/history/<br/>List past scans"]
    end

    classifier["Classifier<br/>Works out the verdict"]
    apple(["Apple's public keys"])

    subgraph db["PostgreSQL"]
        product[("products_product")]
        ingredient[("products_ingredient")]
        certification[("products_certification")]
        user[("accounts_user")]
        scan[("accounts_scan")]
    end

    app --> lookup
    app --> login
    app --> save
    app --> history

    lookup -->|"finds the product"| product
    lookup --> classifier
    classifier -->|reads| ingredient
    classifier -->|reads| certification

    login -->|"checks the token"| apple
    login -->|"finds or creates"| user

    save -->|"finds the product"| product
    save -->|"adds a row"| scan

    history -->|"reads the user's rows"| scan
    history -->|"gets names and brands"| product
```

## Look up a product

`GET /api/products/{barcode}/`

Returns a product with its verdict and the ingredients behind it. It works without login, so people can scan before signing up. It does not save the scan.

**Send:** the barcode in the URL, 8 to 14 digits.

**Get back:** `200`

```json
{
  "barcode": "4000521721619",
  "name": "Gelatine weiß gemahlen",
  "brand": "Dr. Oetker",
  "verdict": "doubtful",
  "certifying_body": null,
  "triggers": [
    {
      "name": "Gelatin",
      "reason": "May be derived from pork, beef, or fish...",
      "matched": true
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `verdict` | `halal`, `haram` or `doubtful` |
| `certifying_body` | Who certified the brand, when that made the product Halal. Otherwise `null` |
| `triggers` | The ingredients that caused the verdict, each with a reason. Empty for Halal |
| `matched` | `false` when the ingredient isn't in our database, or the product's ingredient data is missing or looks incomplete |

The verdict is worked out in this order:

1. No ingredient data: **Doubtful**.
2. Any Haram ingredient: **Haram**, showing the first one found.
3. Any unknown ingredient: **Doubtful**, listing every unknown and Doubtful ingredient. A certification doesn't change this.
4. Only one ingredient, and the product's name doesn't mention it: **Doubtful**, because the data is probably incomplete. A certification doesn't change this.
5. The brand is certified: **Halal**.
6. Any Doubtful ingredient: **Doubtful**, listing all of them.
7. Otherwise: **Halal**.

**Errors:** `400` the barcode isn't 8 to 14 digits, `404` we don't have the product.

## Log in with Apple

`POST /api/auth/apple/`

Swaps the token the app gets from Sign in with Apple for our own tokens. The first login creates the user.

**Send:**

```json
{ "identity_token": "<token from Apple>" }
```

**Get back:** `200`

```json
{ "access": "<token>", "refresh": "<token>" }
```

- `access` proves who the user is on the endpoints that need login. It lasts 15 minutes.
- `refresh` lasts 7 days and is meant for getting a new access token, but **no endpoint accepts it yet**. For now, the app has to call this endpoint again with a new Apple token.

**Errors:** `400` the token is missing, `401` Apple's token is invalid or expired.

## Save a scan

`POST /api/scans/`

Adds a product to the logged-in user's history. The app calls it separately from the lookup.

**Send:**

```json
{ "barcode": "4000521721619" }
```

**Get back:** `201`

```json
{
  "id": 12,
  "barcode": "4000521721619",
  "product_name": "Gelatine weiß gemahlen",
  "scanned_at": "2026-12-29T18:30:00Z"
}
```

**Errors:** `400` the barcode is missing or isn't 8 to 14 digits, `401` not logged in, `404` we don't have the product.

## List past scans

`GET /api/scans/history/`

Returns the logged-in user's own scans, newest first. It never returns another user's scans.

**Send:** nothing is required. Two optional settings go in the URL, such as `?page=2&page_size=50`:

- `page`: which page to get, starting at 1.
- `page_size`: scans per page. The default is 20 and the most is 100.

**Get back:** `200`

```json
{
  "count": 1,
  "next": null,
  "previous": null,
  "results": [
    {
      "id": 12,
      "barcode": "4000521721619",
      "product_name": "Gelatine weiß gemahlen",
      "brand": "Dr. Oetker",
      "scanned_at": "2026-12-29T18:30:00Z"
    }
  ]
}
```

`count` is the total number of scans. `next` and `previous` are the full URLs of the pages on either side, or `null`. Verdicts are not included.

**Errors:** `401` not logged in, `404` the page doesn't exist.

## Rules for every endpoint

**Sending the access token.** Endpoints that need login expect this header:

```
Authorization: Bearer <access token>
```

An invalid or expired token gets a `401` on every endpoint, **even the two that don't need login**. The app should leave the header out when it has no valid token.

**Errors any endpoint can return:**

| Status | Meaning |
|---|---|
| `401` | The access token is invalid or expired |
| `405` | Wrong method, such as `POST` instead of `GET` |
| `429` | Too many requests. The `Retry-After` header says how many seconds to wait |
| `500` | Something went wrong on our side |

**Error format.** The message is in one of two fields, so the app needs to handle both:

- `error` for errors from our own code, such as `{"error": "Product not found."}`. When saving a scan with a bad barcode, `error` holds a list of messages for each field instead of text.
- `detail` for errors from Django REST Framework, such as a missing login, a rate limit or broken JSON.

## The admin site

`/admin/` is Django's built-in website for staff. It is not part of the API and the app never calls it. None of our own tables are set up to appear there yet.

## Where the code is

| What | File |
|---|---|
| Product lookup | [products/views.py](../backend/products/views.py) |
| Verdict logic | [products/classifier.py](../backend/products/classifier.py) |
| Login, saving scans and history | [accounts/views.py](../backend/accounts/views.py) |
| Checking Apple's token | [accounts/apple_auth.py](../backend/accounts/apple_auth.py) |
| Rate limits | [config/settings.py](../backend/config/settings.py) and [config/throttles.py](../backend/config/throttles.py) |
| URLs | [config/urls.py](../backend/config/urls.py), [accounts/urls.py](../backend/accounts/urls.py) and [products/urls.py](../backend/products/urls.py) |
