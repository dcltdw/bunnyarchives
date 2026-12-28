"""One of the two processes in the "many at once" test.

Usage: python -m cipherdb.tests.writer <database path> <threads> <rows per thread>

Says "ready", waits for a line on standard input, then has every thread add its rows. Each
row is its own transaction that reads before it writes, as a real save does.
"""

import datetime
import sys
import threading
import traceback
from decimal import Decimal

import django
from django.conf import settings


def main(path, threads, rows):
    settings.DATABASES["default"]["NAME"] = path
    django.setup()

    from django.db import connection, transaction

    from cipherdb.tests.models import Thing

    failures = []
    start = threading.Barrier(threads)

    def add_rows():
        try:
            start.wait()
            for _ in range(rows):
                with transaction.atomic():
                    number = Thing.objects.count()
                    Thing.objects.create(
                        text=f"row after {number}",
                        amount=Decimal("1.00"),
                        day=datetime.date(2027, 1, 2),
                        at_time=datetime.time(3, 4),
                        moment=datetime.datetime(2027, 1, 2, 3, 4, tzinfo=datetime.UTC),
                        data={},
                        flag=True,
                    )
        except Exception:
            failures.append(traceback.format_exc(limit=0))
        finally:
            connection.close()

    print("ready", flush=True)
    sys.stdin.readline()
    workers = [threading.Thread(target=add_rows) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
