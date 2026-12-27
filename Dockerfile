FROM python:3.12-slim

WORKDIR /app

# Install dependencies first for layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the sync script
COPY storygraph_sync.py .

# Default interval: 900s (15 minutes)
ENV SYNC_INTERVAL=900

# Run immediately on container start, then loop every SYNC_INTERVAL seconds
CMD ["sh", "-c", "while true; do python -u storygraph_sync.py --live; sleep ${SYNC_INTERVAL}; done"]
