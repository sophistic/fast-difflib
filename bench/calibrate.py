"""Raw timings behind the cost model in src/engine.rs.

    python bench/calibrate.py

For one call of find_longest_match on two full sequences, prints what each search method costs:
the pair walk (per pair of equal elements) and the suffix automaton with a dense or a hashed
transition table (per element), built on either side. The constants at the top of engine.rs
were read off this table.
"""

import random
import time

import fast_difflib

# (strategy, table) as understood by the native matcher's test hook
WALK, DENSE_B, HASHED_B, DENSE_A, HASHED_A = (1, 0), (2, 1), (2, 2), (3, 1), (3, 2)


def best_time(call, runs=7):
    best = float("inf")
    for _ in range(runs):
        started = time.perf_counter()
        call()
        best = min(best, time.perf_counter() - started)
    return best


def main():
    rng = random.Random(9)
    print(f"{'n':>6} {'sigma':>6} {'pairs':>10} | {'walk':>9} {'ns/pair':>7} | {'dense B':>9} {'ns/el':>6} | {'hashed B':>9} {'ns/el':>6} | {'dense A':>9} {'hashed A':>9}")
    for n in (200, 2_000, 20_000):
        for sigma in (2, 4, 16, 64, 256, 1024, 8192):
            alphabet = [chr(0x100 + i) for i in range(sigma)]
            a = "".join(rng.choice(alphabet) for _ in range(n))
            b = list(a)
            for _ in range(n // 50):
                b[rng.randrange(n)] = rng.choice(alphabet)
            b = "".join(b)
            pairs = sum(a.count(c) * b.count(c) for c in set(b))
            engine = fast_difflib.SequenceMatcher(None, a, b, autojunk=False)._native()
            row = []
            for method in (WALK, DENSE_B, HASHED_B, DENSE_A, HASHED_A):
                too_slow = method == WALK and pairs > 3e8
                too_big = method[1] == 1 and (2 * n + 1) * (min(sigma, n) + 1) > 3e8
                if too_slow or too_big:
                    row.append(float("nan"))
                    continue
                engine._force(*method)
                repeats = max(1, 200_000 // n)

                def run():
                    for _ in range(repeats):
                        engine.find_longest_match(0, n, 0, n)

                row.append(best_time(run) / repeats)
            walk, dense_b, hashed_b, dense_a, hashed_a = row
            print(
                f"{n:>6} {sigma:>6} {pairs:>10} | {walk * 1e6:>8.1f}u {walk * 1e9 / pairs:>7.2f} | {dense_b * 1e6:>8.1f}u {dense_b * 1e9 / n:>6.1f} |"
                f" {hashed_b * 1e6:>8.1f}u {hashed_b * 1e9 / n:>6.1f} | {dense_a * 1e6:>8.1f}u {hashed_a * 1e6:>8.1f}u"
            )


if __name__ == "__main__":
    main()
