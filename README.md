# Queueless - Intelligent Queue Management System

Backend for digital queues: multiple queues, unique tokens, counters, priority tokens and live waiting-time estimates.
Built with FastAPI and SQLite.

## Run
```bash
pip install -r requirements.txt
uvicorn app:app --reload
```
Open http://127.0.0.1:8000/ for the built-in demo page (works offline) or http://127.0.0.1:8000/docs for the Swagger UI. The database file `queueless.db` is created on first start.

## Test
```bash
pytest -q
```

## How it works
- **Unique tokens:** each queue has a counter, incremented inside a locked transaction, so numbers never repeat (`Q1-001`, `Q1-002`, ...).
- **Calling next:** a counter calls the next eligible token: priority tokens first, then the lowest number. A counter can serve only one customer at a time.
- **No duplicate processing:** a token can only be served or skipped while it is `serving`, and cancelled only while `waiting` or `serving`. Other changes return `409`.
- **Waiting time:** `customers ahead x average service time / open counters`. It is computed from live data on every request, so positions and waits update when customers or counters change state (cancel, skip, a counter opens or closes).
- **Concurrency:** `BEGIN IMMEDIATE` transactions stop two counters from taking the same token.

## Token statuses
`waiting` -> `serving` -> `served` or `skipped`. A token can also become `cancelled` while waiting or serving.

## API examples (cURL)
A Postman collection is included: import `Queueless.postman_collection.json` and run the requests in order on a fresh database.
```bash
# 1. Create a queue (average 5 minutes per customer)
curl -X POST localhost:8000/queues -H "Content-Type: application/json" \
  -d '{"name":"General OPD","avg_service_minutes":5}'

# 2. Open two counters
curl -X POST localhost:8000/counters -H "Content-Type: application/json" -d '{"queue_id":1,"name":"Counter 1"}'
curl -X POST localhost:8000/counters -H "Content-Type: application/json" -d '{"queue_id":1,"name":"Counter 2"}'

# 3. Customers take tokens (priority 1 = emergency)
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Ayesha"}'
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Bilal"}'
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Sara","priority":1}'

# 4. Token details: position and estimated wait
curl localhost:8000/tokens/2

# 5. Counter 1 calls the next customer (Sara first, because of priority)
curl -X POST localhost:8000/counters/1/call-next

# 6. Mark served, skipped or cancelled
curl -X POST localhost:8000/tokens/3/serve
curl -X POST localhost:8000/tokens/1/skip
curl -X POST localhost:8000/tokens/2/cancel

# 7. Close a counter and view the whole queue
curl -X PATCH localhost:8000/counters/2 -H "Content-Type: application/json" -d '{"status":"closed"}'
curl localhost:8000/queues/1/status
```

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | `/queues` | Create a queue |
| GET | `/queues` | List queues |
| GET | `/queues/{id}/status` | Counts, counters, waiting list with positions and estimates |
| POST | `/queues/{id}/tokens` | Issue a unique token |
| GET | `/tokens/{id}` | Token details, position and estimated wait |
| POST | `/tokens/{id}/serve` `/skip` `/cancel` | Update a token |
| POST | `/counters` | Create a counter |
| PATCH | `/counters/{id}` | Open or close a counter |
| POST | `/counters/{id}/call-next` | Call the next eligible customer |

## Schema
`queues(id, name, avg_service_minutes, last_token_number)` -
`counters(id, queue_id, name, status, avg_service_minutes, current_token_id)` -
`tokens(id, queue_id, number, code, customer_name, priority, status, counter_id, created_at, called_at, finished_at)`

## Architecture
A Postman collection is included: import `Queueless.postman_collection.json` and run the requests in order on a fresh database.
```mermaid
flowchart LR
    A[Demo page: index.html] -->|JSON over HTTP| C[FastAPI app: app.py]
    B[cURL / Postman / Swagger /docs] -->|JSON over HTTP| C
    C --> D[Rules: call-next order, state checks, wait estimate]
    D -->|BEGIN IMMEDIATE transactions| E[(SQLite: queueless.db)]
```

## Database schema

```mermaid
erDiagram
    QUEUES ||--o{ COUNTERS : has
    QUEUES ||--o{ TOKENS : issues
    COUNTERS ||--o{ TOKENS : serves
    QUEUES {
        int id PK
        text name UK
        real avg_service_minutes
        int last_token_number
    }
    COUNTERS {
        int id PK
        int queue_id FK
        text name
        text status
        real avg_service_minutes
        int current_token_id
    }
    TOKENS {
        int id PK
        int queue_id FK
        int number
        text code UK
        text customer_name
        int priority
        text status
        int counter_id FK
        text called_at
        text finished_at
    }
```

## Token life cycle

```mermaid
stateDiagram-v2
    [*] --> waiting: issue token
    waiting --> serving: counter calls next
    serving --> served: mark served
    serving --> skipped: mark skipped
    waiting --> cancelled: cancel
    serving --> cancelled: cancel
```

## Design decisions

- **SQLite:** zero setup, so judges can run the project with two commands. All data survives a restart.
- **`BEGIN IMMEDIATE` transactions:** issuing a token and calling the next customer lock the database for writing, so two clients can never get the same token number or the same customer.
- **State checks:** a token can only move along the life cycle above. Any other change returns `409`, which prevents duplicate processing.
- **Live estimates:** positions and waits are calculated on every request from current data, so they update when a customer or counter changes state.
- **Waiting time:** if a counter is free the wait is 0. Otherwise it is `rounds needed x average service time / open counters`. It is computed from live data on every request, so positions and waits update when customers or counters change state (cancel, skip, a counter opens or closes).
- **Priority:** priority tokens are called before normal ones. Within each group, the lowest token number goes first.
- **Known limits:** SQLite suits one server. A production system would use PostgreSQL and push updates over WebSockets instead of the page refreshing every 3 seconds.
