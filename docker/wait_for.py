"""Block until each host:port TCP target accepts a connection. Used by the API
container so it waits for Qdrant/Ollama/MinIO before starting."""
import socket
import sys
import time

for target in sys.argv[1:]:
    host, _, port = target.partition(":")
    port = int(port or 80)
    while True:
        try:
            with socket.create_connection((host, port), timeout=2):
                print(f"[wait] {target} up", flush=True)
                break
        except OSError:
            print(f"[wait] {target} not ready, retrying...", flush=True)
            time.sleep(2)
