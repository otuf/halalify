# Halalify

Halalify tells you whether a food product is **Halal**, **Haram** or **Doubtful** from its
barcode. It also names the ingredient behind the verdict and explains why.

It is for Muslim shoppers in the US and Europe, where labels are full of ingredients with an
unclear source, such as gelatin, enzymes and natural flavors.

> **Status: early development.** The backend API works, but the iPhone app hasn't been
> started. Verdicts aren't reliable yet. Many products are Doubtful only because our
> ingredient list is still short. A few may be wrongly marked Halal, because the label data
> we import can leave ingredients out. Don't use it to decide what to eat.

## How it works

1. You send a product's barcode to the API.
2. Halalify finds the product in its database, which comes from
   [Open Food Facts](https://world.openfoodfacts.org).
3. It checks each ingredient on the label against its own ingredient list.
4. It returns a verdict with the ingredients and reasons behind it.

| Verdict | When you get it |
|---|---|
| Haram | At least one ingredient is Haram. A certification never changes this. |
| Doubtful | An ingredient is unclear or unknown, or the ingredient data is missing or looks incomplete. |
| Halal | The ingredient data looks complete, and every ingredient is known to be Halal or the brand is certified with no Haram or unknown ingredients. |

### Example

Look up a bag of Circus Peanuts candy:

```bash
curl http://localhost:8000/api/products/0011822101110/
```

```json
{
  "barcode": "0011822101110",
  "name": "Circus Peanuts",
  "brand": "Big Win",
  "verdict": "haram",
  "certifying_body": null,
  "triggers": [
    {
      "name": "Pork Gelatin",
      "reason": "Gelatin derived from pig bones or skin — haram regardless of processing method.",
      "matched": true
    }
  ]
}
```

`triggers` lists the ingredients behind the verdict. `matched` is `false` when an ingredient
isn't in Halalify's list yet.

## Run it

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), running.

**1. Get the code and create your settings file.** This replaces any existing `backend/.env`.

```bash
git clone https://github.com/otuf/halalify.git && cd halalify
cat > backend/.env <<EOF
DEBUG=True
SECRET_KEY=$(openssl rand -hex 32)
DATABASE_URL=postgres://halalify:localdevpassword@db:5432/halalify
EOF
```

**2. Start everything.**

```bash
docker compose up -d --build --wait
```

**3. Add some products.** This downloads a 100 MB sample, about 17,000 products.

```bash
curl -L -r 0-99999999 --create-dirs -o backend/data/sample.jsonl.gz https://static.openfoodfacts.org/data/openfoodfacts-products.jsonl.gz
docker compose exec api python manage.py import_off_products --source data/sample.jsonl.gz
```

Now try the [example](#example) above. To stop, run `docker compose stop`. To start again, run
`docker compose up -d`.

> Don't run `docker compose down -v`. It deletes the database, including every imported product.

<details>
<summary>Import every product instead (about 12 GB)</summary>

```bash
curl -L --create-dirs -o backend/data/openfoodfacts-products.jsonl.gz https://static.openfoodfacts.org/data/openfoodfacts-products.jsonl.gz
docker compose exec api python manage.py import_off_products --skip-download
```

</details>

## Configuration

Settings are environment variables, kept in `backend/.env`. Git ignores that file, so never put
real secrets anywhere else. After changing it, run `docker compose restart api`.

| Variable | What it's for | On your computer | In production |
|---|---|---|---|
| `SECRET_KEY` | Signs login tokens and sessions. Required. | Any long random value | A different one, kept private |
| `DATABASE_URL` | The PostgreSQL address and login. Required. | As in step 1. Docker Compose sets the real value for the API. | Your database's address |
| `DEBUG` | Shows detailed error pages. | `True` | `False` (default) |
| `ALLOWED_HOSTS` | The domains the API answers on, separated by commas. | Leave out (default: `localhost,127.0.0.1`) | Your domain |
| `SECURE_SSL_REDIRECT` | Sends HTTP visitors to HTTPS. | Leave out (default: `False`) | `True` |
| `APPLE_APP_BUNDLE_ID` | The iPhone app's ID, used to check Sign in with Apple. | Only needed to test login | The app's bundle ID |
| `CORS_ALLOWED_ORIGINS` | Websites allowed to call the API from a browser. | Leave out (default: none) | Only needed for a website |

[`.env.example`](.env.example) is a template with production-style values. The code doesn't use
its `REDIS_URL`, `APPLE_TEAM_ID`, `APPLE_KEY_ID` or `APPLE_PRIVATE_KEY_PATH` yet.

## Run the tests

With the containers running:

```bash
docker compose exec api python manage.py test    # tests
docker compose exec checks ruff check .          # code style
docker compose exec checks ruff format .         # fixes formatting
docker compose exec checks mypy .                # types
```

The tests use a temporary database, so they never touch your products. To run only some of them,
add a name, such as `test products` or `test products.tests.ClassifierTest`.

## Make changes

**Set up once.** You need [Homebrew](https://brew.sh). This turns on a scan that blocks commits
containing secrets, and adds the `git ship` command:

```bash
brew install gitleaks gh && gh auth login
git config core.hooksPath .githooks
git config alias.ship '!scripts/ship.sh'
```

**For each change:**

1. Edit the code in `backend/`. The running API picks up changes by itself. The verdict logic is in
   [`products/classifier.py`](backend/products/classifier.py).
2. Add or update tests in that app's `tests.py`, then run the checks above.
3. Commit on `main`, then run `git ship`. It runs every check on GitHub and updates `main` only if
   they all pass. This needs write access. Without it, open a pull request from a fork.

Some changes need an extra step:

| If you change | Run |
|---|---|
| A database model | `docker compose exec api python manage.py makemigrations`, then `docker compose restart api` |
| A requirements file or the Dockerfile | `docker compose up -d --build` |

The code style rules are in [`CLAUDE.md`](CLAUDE.md). The full plan and past decisions are in
[`docs/spec.md`](docs/spec.md).
