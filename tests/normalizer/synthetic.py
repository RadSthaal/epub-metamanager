"""Generate JSON records with no external data. Also time validation separately from generation."""

import json
import platform
import statistics
import sys
import time

from metadata_normalizer import analyze, analyze_collection


def records(n):
    for i in range(n):
        yield {
            "title": f"  The   Book {i} ",
            "authors": ["García" if i % 2 else "Garcia"],
            "series_index": f"00{i}.50",
            "date": "2024/2",
            "language": "SV_se",
            "tags": ["Art", "art"],
            "private": {"id": i},
        }


if __name__ == "__main__":
    if "--bench" in sys.argv:
        print(platform.python_version(), platform.system(), platform.machine())
        for n in (1, 1000, 10000):
            data = list(records(n))
            for label, job in [
                ("single", lambda data=data: analyze(data[0], "epub3")),
                ("collection", lambda data=data: analyze_collection(data)),
            ]:
                if label == "single" and n != 1:
                    continue
                results = []
                for _ in range(5):
                    start = time.perf_counter()
                    report = job()
                    results.append((time.perf_counter() - start) * 1000)
                    assert getattr(report, "complete", True)
                print(label, n, round(statistics.median(results), 3), "ms")
    else:
        print(json.dumps(list(records(5)), indent=2))
