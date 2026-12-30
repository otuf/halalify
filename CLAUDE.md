# Halalify

## About

Halalify is an iOS app for Muslim consumers in the US and Europe. You scan a product's barcode and it tells you whether the product is **Halal**, **Haram** or **Doubtful**, and which ingredient caused that verdict and why.

- A Haram ingredient always makes the product Haram, even if the brand is certified.
- A brand certification can turn Doubtful into Halal, but only when every ingredient is known.
- Unknown ingredients or missing data mean **Doubtful, never Halal**. Wrongly calling something Halal is the worst mistake this app can make.
- Never show a verdict without the ingredient and the reason behind it.

[docs/spec.md](docs/spec.md) has the full scope, past decisions and security requirements. Read the relevant section before adding a feature, endpoint, table or dependency. Build v1 features only, and don't reopen decisions it marks as rejected.

## Tech stack

| Part | Choice |
|---|---|
| Backend | Python 3.13, Django 5.2, Django REST Framework, in `backend/` |
| Database | PostgreSQL 16 |
| Local development | Docker Compose: `api` (Django), `db` (PostgreSQL) and `checks` (Ruff and Mypy) containers |
| Login | Sign in with Apple, then our own JWTs |
| Product data | One-time import from Open Food Facts |
| Linting and formatting | Ruff, configured in `backend/pyproject.toml` |
| Type checking | Mypy with Django support, same config file |
| iOS app | Swift and SwiftUI (not started) |
| Cache | Redis (planned, not connected) |
| Docker image | `backend/Dockerfile`, on Alpine, plus `curl` for the product import. Production serves it with Gunicorn, and `docker-compose.yml` runs Django's own server instead |
| CI | GitHub Actions, in `.github/workflows/ci.yml` |
| Hosting | Railway (planned) |

Where things are in `backend/`:
- `products/classifier.py`: the verdict logic
- `products/`: products, ingredients, certifications and the import command
- `accounts/`: users, Apple login and scan history
- `config/`: settings, rate limits and error handling

## Running the project

Django, Postgres and the code checking tools each run in their own Docker container. Run these from the project root:

```bash
docker compose up --build -d              # start everything: http://localhost:8000/api/
docker compose logs -f api        # watch Django's output
docker compose stop               # stop everything
docker compose up -d --build      # after changing a requirements file or the Dockerfile
docker compose exec api python manage.py makemigrations   # after changing models
docker compose restart api        # after pulling or adding migrations: applies them
```

- The `api` container shares the `backend/` folder, so code changes take effect by themselves.
- Only this computer can reach the API. The database has no port on the Mac: only `api` can reach it, over a private network. For a database prompt, run `docker compose exec db psql -U halalify`.
- The Claude Code hooks run Ruff and Mypy in the `checks` container after every Python edit. If they report that they couldn't run, start Docker Desktop. They start the container themselves.
- Another hook runs `docker compose stop` after `/clear`, so start the containers again with `docker compose up -d` when you need them.

First-time setup, from the project root:

```bash
brew install gitleaks
git config core.hooksPath .githooks       # turn on the secret scan
git config alias.ship '!scripts/ship.sh'  # turn on git ship
cp .env.example backend/.env              # then fill in local values
docker compose up -d --build
docker compose exec api python manage.py import_off_products   # downloads about 12 GB
```

For local work, set these in `backend/.env`: `DEBUG=True`, `SECURE_SSL_REDIRECT=False`, `ALLOWED_HOSTS=localhost,127.0.0.1` and a `SECRET_KEY`. Leave `DATABASE_URL` as it is: `docker-compose.yml` replaces it inside the container.

**Change the database schema only through Django models and migrations**, never with SQL run directly against the database.

**Never run `docker compose down -v`**: it deletes the imported products.

## Testing

Run from the project root with the containers running. Tests use a separate temporary database, so they never touch real data.

```bash
docker compose exec api python manage.py test                                  # everything
docker compose exec api python manage.py test products                         # one app
docker compose exec api python manage.py test products.tests.ClassifierTest    # one class
docker compose exec checks ruff check .                                       # lint
docker compose exec checks mypy .                                             # types
```

- Tests live in each app's `tests.py`. Add or update them with every behavior change, and write a failing test first when fixing a bug.
- Classifier changes need tests for what should match **and** what should not.
- API tests should cover success, bad input, and access without login or to another user's data.
- Never call Apple or any other outside service from a test. Mock it.
- Before calling work done, run all the tests and `ruff check .`, and report any failures.
- `main` only accepts commits that have passed CI, so a plain `git push` to it is refused. Commit on `main`, then run `git ship`: it runs CI on a temporary branch and moves `main` only if everything passes. No pull request is needed. If CI fails, fix the problem and never weaken the branch protection to get around it.
- Add new packages to `requirements.txt` (production) or `requirements-dev.txt` (tools) with an exact version. CI fails on packages with known vulnerabilities.

## Code style

These rules apply to all new code and to any function you change.

**Comment every function.** Write a multi-line docstring in plain English that a beginner could follow. Say what the function does, then describe its parameters and what it returns. Inside the function, only comment on *why* something is done when it isn't obvious.

**Write every type explicitly.** This covers every new variable, parameter and return value, including `-> None`. Use modern syntax such as `str | None` and `list[str]`, and avoid `Any`. The only exceptions are loop variables and unpacked tuples, which Python can't annotate inline, and Django model fields, serializer fields, `Meta` options and enum members. A hook checks this after every edit: fix what it reports right away, with the real type and never with `Any` or `# type: ignore`.

```python
def count_haram(ingredients: list[Ingredient]) -> int:
    """
    Count how many of a product's ingredients are Haram.

    Parameters:
        ingredients: The known ingredients found on the product's label.

    Returns:
        The number of Haram ingredients, or 0 if there are none.
    """
    haram: list[Ingredient] = [i for i in ingredients if i.category == Ingredient.Category.HARAM]
    total: int = len(haram)
    return total
```

In Swift, follow the same rules with `///` comments and explicit types, such as `let total: Int = 0`.

## Security

- Never commit secrets. They belong in `backend/.env`, which git ignores. Never skip the secret scan with `--no-verify`.
- Use the Django ORM, never SQL built from strings.
- Every endpoint needs input validation, a rate limit and a login check. Only product lookup and Apple login are open to everyone.
- Always filter user data by `request.user`, never by an ID sent from the app.
- Never log tokens or personal data, or return internal error details.
