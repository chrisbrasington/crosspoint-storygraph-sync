# CrossPoint to StoryGraph Sync

Automatically syncs reading progress for a single CrossPoint Sync user (`chris`) to The StoryGraph using browser session cookies. Books already matching the saved percentage in `storygraph_sync_state.json` are skipped without contacting StoryGraph.

## Folder Layout
```text
~/containers/crosspoint-sync/
├── docker-compose.yml
└── storygraph-sync/
    ├── Dockerfile
    ├── requirements.txt
    ├── storygraph_sync.py
    ├── .env
    └── data/
        └── storygraph_sync_state.json
```

## Setup
1. **Configure `.env`:**
   ```env
   CROSSPOINT_URL=http://crosspoint-sync:8080
   CROSSPOINT_USER=chris
   CROSSPOINT_PASS=your-crosspoint-password
   STORYGRAPH_USER=your_storygraph_username
   STORYGRAPH_SESSION_COOKIE=your_session_cookie
   STORYGRAPH_REMEMBER_TOKEN=your_remember_token
   STATE_FILE=/app/data/storygraph_sync_state.json
   ```
2. **Start the container** from `~/containers/crosspoint-sync/`:
   ```bash
   docker compose up -d --build storygraph-sync
   ```

## Common Commands
* **View logs:** `docker compose logs -f storygraph-sync`
* **Dry-run test:** `docker compose exec storygraph-sync python storygraph_sync.py`
* **Manually map a tricky title:**
  ```bash
  docker compose exec storygraph-sync python storygraph_sync.py --map "Book Title" "https://thestorygraph.com<UUID>"
  ```
* **Refresh expired StoryGraph cookies:** Update `.env`, then run:
  ```bash
  docker compose up -d --force-recreate storygraph-sync
  ```

