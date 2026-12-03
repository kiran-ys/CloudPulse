"""CPU stress generator for demos: python -m app.stress 45
Starts one busy-loop process per CPU core for the given number of seconds.
(Lives in a real module because macOS/Windows 'spawn' child processes must import their target.)"""
import multiprocessing as mp
import sys
import time


def burn(seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        pass


def main(seconds: float) -> None:
    procs = [mp.Process(target=burn, args=(seconds,), name=f"cloudpulse-stress-{i}") for i in range(mp.cpu_count())]
    for p in procs:
        p.start()
    for p in procs:
        p.join()


if __name__ == "__main__":
    main(float(sys.argv[1]) if len(sys.argv) > 1 else 30)
