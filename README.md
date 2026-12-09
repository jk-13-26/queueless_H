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
