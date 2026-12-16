"""Drain the transactional outbox without starting another API server."""
import sys
from time import sleep
from app.database import dispatch

if __name__ == "__main__":
    while True:
        try:
            count = dispatch()
            if count:
                print("Delivered batches", count, flush=True)
        except RuntimeError as error:
            print(error, file=sys.stderr, flush=True)
        sleep(15)
