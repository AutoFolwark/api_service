# Project instructions

Public API for Copart and IAAI lots. Python 3.13, Poetry, FastAPI, async SQLAlchemy, Alembic, Redis, httpx. Imports are top-level from the repo root (`main`, `routers`, `database`). There is no `src` package.

Three runtimes share this code:

- HTTP app: `main.py`. Local `python main.py` listens on port 8001. The Docker image runs uvicorn on port 8000.
- gRPC app: `serve_rpc.py` (`GRPC_SERVER_PORT`, default 50051).
- Lambda handlers in `aws_lambda_functions/`. They are not FastAPI routes.

## Commands

- `poetry run pytest` — tests. `pythonpath` is `.`. CI treats pytest exit code 5 (nothing collected) as success.
- `poetry run ruff format` and `poetry run ruff check --select I --fix` — format and sort imports. Line length 88, target 3.13. Ruff lint is import order only.
- `poetry run alembic upgrade head` — apply migrations. `entrypoint.sh` does this after Postgres is ready.
- `poetry run python serve_rpc.py` — gRPC server.

## HTTP

Public routes are mounted on `public_v1_router` in `main.py` under `/public/v1`. Health is `GET /health` and stays outside that prefix. Follow `routers/v1/lots.py`: `APIRouter`, `Depends(get_async_db)`, `Depends(get_auction_api_service)`, and `@cache` from `fastapi_cache`.

Query and body models go in `request_schemas/`. Lot search params live in `auction_api/types/search.py`. Response models go in `schemas/` or `auction_api/types/`.

Raise `rfc9457.NotFoundProblem` or `BadRequestProblem`. `fastapi-problem` is registered in `main.py` and turns those into RFC 9457 responses. The gRPC servicer maps the same exceptions to status codes.

FastAPI cache TTLs: current-lot list 60 minutes, VIN or lot lookup 15 minutes, current bid 5 minutes, filters 6 hours. Those decorators use `query_key_builder` in `services/http_cache.py` so the key is the path and query, not the client or session. Redis comes from `services/redis_client.py`, initialized in the FastAPI lifespan and again in the gRPC process (`prefix="fastapi-cache"`). Upstream responses use `cached_provider_call` in `services/provider_cache.py`, shared by HTTP and gRPC. `rpc_server/cache.py` remains only for the gRPC current bid and current-lot list.

Locale comes from the `NEXT_LOCALE` cookie via `services.field_translations.get_locale`. Supported codes: `en`, `pl`, `uk`, `cs`, `de`, `sl`. Lot and filter copy is translated from `translations/lot_field_values.json`. `settings.SITEMAP_LANGUAGES` must stay the same set.

## Upstream auction API

`AuctionApiClient` in `auction_api/api.py` talks to `https://api.apicar.store/api` with the `api-key` header (`settings.AUCTION_API_KEY`). Add a call by declaring an `EndpointSchema` on the client and using `request_with_schema`. Routers should not call httpx themselves.

`BaseClient` retries network errors and 5xx responses three times. List values are sent as repeated query keys. Leave that flattening in place.

`search` on list endpoints is `exclude=True`. Decode it with `services/search_query_decoder.py` and apply the result locally. Do not forward the raw string upstream. When `auction_date_from` is omitted on current lots, the handler sets it to now in UTC.

History endpoints are billed as archival requests. Do not call `GET /db/history-cars/updbd` or `GET /cars/lot-id/all`. Do not add a background history sync.

Lot lookup checks `saved_lots` first, including sold rows. A numeric id is a lot id; anything else is a VIN. On a miss, a lot id calls `GET /cars/lot-id/web` (`GET_LOT_BY_ID_FOR_WEB`) once. That catalog call works for active and sold lots, returns the lot and a sales count, and is not archival. Do not call `GET /cars/{lotId}` first. A VIN calls `GET /cars/vin` and, only on 404, `GET /cars/vin/all`. `get_lot_vin_or_lot_id` is the shared order for HTTP and gRPC `GetLot`. If image URLs fail validation, null those fields and still return the lot.

Full sale rows stay on `sale-histories/lot-id` and `sale-histories/vin`. Fetch them once for a sold `saved_lots` row through `ensure_sale_history`, then read the stored JSON. Do not call those endpoints again when `sale_history_fetched_at` is set. `POST /sale-histories/info` is declared and unused; it does not replace the stored sale rows.

Similar-sales prices call `GET /history-cars/statistic`, not `GET /history-cars`. The similar-sales list still uses `GET /history-cars`. History search accepts `size` 1–30, and the handler clamps the outbound `size` to 25 because `/history-cars` rejects anything higher.

Provider-cache TTLs: current lot 15 minutes, not-found 12 hours, unsold history 6 hours, sold history 30 days, history listing 1 hour, similar sales and price statistics 7 days. Go through `cached_provider_call` for these. Do not give the same upstream call a second cache key.

## Domain rules

Site values are `1` / `copart`, `2` / `iaai`, and `3` / `all`. `SiteIn` normalizes names to the numeric enum through `AuctionApiUtils`. Stored and compared site ids are numbers.

`auction_type=timed` is valid only for IAAI (`site=2`). `CurrentSearchParams.validate_auction_type_site` must keep rejecting every other site with 422.

Current and history list `size` is 1–30 (`CommonSearchParams`). Keep that cap on new search endpoints. History requests sent upstream stay at 25.

## Database

Async sessions come from `get_async_db` in `database/db/session.py`. CRUD classes subclass `BaseService` and take the session in `__init__` (see `database/crud/car_make.py`).

`DEBUG=True` (the default) uses `db.sqlite` via aiosqlite. `DEBUG=False` uses Postgres (`asyncpg` at runtime, a sync URL for Alembic). `alembic/env.py` follows the same switch. New tables are Alembic revisions in `alembic/versions/`. Import new models from `database/models/__init__.py` so autogenerate sees them. Do not edit revisions that have already been applied.

Filter rows (make, model, damage, document, drive, status, transmission, vehicle type) are seeded by `scripts/init_db.py` and `scripts/create_makes_models.py`.

`saved_lots` stores a sold lot's `sale_history`, `sale_status`, `sale_date`, `purchase_price`, and `sale_history_fetched_at`. Both upsert paths in `aws_lambda_functions/saved_lots_upsert.py` exclude those columns, including `replace=True`. A feed rewrite must not clear a stored sale result.

## Settings and logging

Settings are `config.settings` (`pydantic-settings`, `.env`). Database env names are `API_DB_NAME`, `API_DB_USER`, and `API_DB_PASS`. Importing `config` calls `load_secrets()`, which may read AWS Secrets Manager and Infisical. Do not hardcode hosts, credentials, or feature flags.

Log with `core.logger.logger` (loguru). Put request ids, lot ids, and site on `extra`. `truncate_log_value` is for large payloads.

## gRPC and generated code

Servicer: `rpc_server/lot_rpc.py`. Protos are generated into `rpc_server/gen/` from `rpc_server/buf.gen.yaml` (`buf.build/autofolwark/main`). Do not edit that tree. It is excluded from Ruff and pre-commit. Reflection is enabled only when `ENVIRONMENT=development`.

## Lambdas

`aws_lambda_functions/` holds sitemap generation, lot SEO, full-lot setup, and saved-lot upsert. Keep handlers importable without a FastAPI request. The lot sync uses `GET /db/cars/update` and `GET /db/cars/deleted` only. Sitemap URL helpers used by the generator are covered by `tests/test_sitemap_lot_urls.py` and `tests/test_sitemaps_router.py`.

## Tests

Tests are plain pytest functions under `tests/`. Prefer small fakes over spinning up the app when the unit does not need HTTP. Run `poetry run pytest` before finishing a behavior change.
