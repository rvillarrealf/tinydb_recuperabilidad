#!/usr/bin/env python3
"""Evalúa la recuperabilidad de TinyDB ante fallos durante una escritura.

Requiere TinyDB 4.9.0 y Windows, macOS o Linux.

Ejemplos:
    python evaluacion_recuperabilidad_windows.py e1
    python evaluacion_recuperabilidad_windows.py e2 --n 150
    python evaluacion_recuperabilidad_windows.py e3 --n 60

Cada comando guarda sus resultados en resultados_<comando>.json.
"""

import argparse
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import tinydb
from tinydb import TinyDB
from tinydb.middlewares import CachingMiddleware
from tinydb.storages import JSONStorage, MemoryStorage, Storage

SEED = 2026
N_DOCS = 100


class AtomicJSONStorage(Storage):
    """Escribe en un temporal y sustituye el archivo al terminar."""

    def __init__(self, path, **kwargs):
        self.path = path
        self.kwargs = kwargs
        if not os.path.exists(path):
            Path(path).touch()

    def read(self):
        with open(self.path, encoding="utf-8") as file:
            text = file.read()
        return json.loads(text) if text else None

    def _write_tmp(self, tmp, serialized):
        with open(tmp, "w", encoding="utf-8") as file:
            file.write(serialized)
            file.flush()
            os.fsync(file.fileno())

    def write(self, data):
        serialized = json.dumps(data, **self.kwargs)
        tmp = self.path + ".tmp"
        try:
            self._write_tmp(tmp, serialized)
            os.replace(tmp, self.path)
            if os.name != "nt":
                directory = os.path.dirname(os.path.abspath(self.path))
                fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def close(self):
        pass


class InjectedFailure(Exception):
    pass


class CutHandle:
    def __init__(self, handle, cut):
        self.handle = handle
        self.cut = cut

    def write(self, text):
        self.handle.write(text[: self.cut])
        self.handle.flush()
        raise InjectedFailure

    def __getattr__(self, name):
        return getattr(self.handle, name)


class CutAtomicStorage(AtomicJSONStorage):
    cut = 0

    def _write_tmp(self, tmp, serialized):
        with open(tmp, "w", encoding="utf-8") as file:
            file.write(serialized[: self.cut])
        raise InjectedFailure


def base_docs(count=N_DOCS):
    return [
        {"id": i, "estado": "pend", "v": "000000", "nota": "texto fijo"}
        for i in range(1, count + 1)
    ]


def make_storage(kind):
    if kind == "json":
        return JSONStorage
    if kind == "atomic":
        return AtomicJSONStorage
    if kind == "cache1000":
        return CachingMiddleware(JSONStorage)
    if kind == "cache10":
        class Cache10(CachingMiddleware):
            WRITE_CACHE_SIZE = 10

        return Cache10(JSONStorage)
    raise ValueError(f"Almacenamiento desconocido: {kind}")


def snapshot(path):
    """Reabre la base; devuelve None si el archivo JSON no se puede leer."""
    try:
        db = TinyDB(path)
        try:
            return {doc.doc_id: dict(doc) for doc in db.all()}
        finally:
            db.close()
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def state_after(op):
    db = TinyDB(storage=MemoryStorage)
    db.insert_multiple(base_docs())
    before = {doc.doc_id: dict(doc) for doc in db.all()}
    op(db)
    after = {doc.doc_id: dict(doc) for doc in db.all()}
    db.close()
    return before, after


def classify(state, before, after):
    if state is None:
        return "D"
    if state == before:
        return "A"
    if state == after:
        return "B"
    return "C"


def classify_update_state(saved, initial_docs):
    expected_ids = set(range(1, initial_docs + 1))
    if set(saved) != expected_ids:
        return "incomplete"

    expected_docs = {
        doc_id: doc
        for doc_id, doc in enumerate(base_docs(initial_docs), start=1)
    }
    values = set()
    for doc_id in expected_ids:
        doc = saved[doc_id]
        expected = expected_docs[doc_id]
        if set(doc) != set(expected):
            return "incomplete"
        if any(
            doc.get(field) != expected[field]
            for field in ("id", "estado", "nota")
        ):
            return "incomplete"

        value = doc.get("v")
        if not isinstance(value, str) or len(value) != 6 or not value.isdigit():
            return "incomplete"
        values.add(value)

    return "consistent" if len(values) == 1 else "mixed"


OPERATIONS = {
    "insertar": lambda db: db.insert(
        {"id": 101, "estado": "pend", "v": "000000", "nota": "nuevo"}
    ),
    "actualizar_todos": lambda db: db.update({"estado": "done"}),
    "eliminar_primero": lambda db: db.remove(doc_ids=[1]),
}


def e1():
    """Inyecta un fallo en cada posición de escritura de tres operaciones."""
    with tempfile.TemporaryDirectory() as temp_dir:
        template = os.path.join(temp_dir, "template.json")
        db = TinyDB(template)
        db.insert_multiple(base_docs())
        db.close()

        results = {"n_docs": N_DOCS, "operations": {}}
        for name, op in OPERATIONS.items():
            before, after = state_after(op)
            memory_db = TinyDB(storage=MemoryStorage)
            memory_db.insert_multiple(base_docs())
            op(memory_db)
            length = len(json.dumps(memory_db.storage.read()))
            memory_db.close()

            operation_result = {"cut_positions": length + 1}
            for kind in ("json", "atomic"):
                outcomes = []
                for cut in range(length + 1):
                    path = os.path.join(temp_dir, f"{name}_{kind}.json")
                    shutil.copyfile(template, path)
                    if kind == "json":
                        test_db = TinyDB(path)
                        test_db.storage._handle = CutHandle(
                            test_db.storage._handle, cut
                        )
                    else:
                        CutAtomicStorage.cut = cut
                        test_db = TinyDB(path, storage=CutAtomicStorage)
                    try:
                        op(test_db)
                    except InjectedFailure:
                        pass
                    finally:
                        test_db.close()
                    outcomes.append(classify(snapshot(path), before, after))
                    temp_path = path + ".tmp"
                    if os.path.exists(temp_path):
                        os.remove(temp_path)
                operation_result[kind] = {
                    outcome: outcomes.count(outcome) for outcome in "ABCD"
                }
            results["operations"][name] = operation_result
        return results


def child(kind, workload, path):
    db = TinyDB(path, storage=make_storage(kind))
    count = 0
    while True:
        count += 1
        if workload == "update":
            db.update({"v": f"{count:06d}"})
        else:
            db.insert({"i": count, "nota": "texto fijo"})
        print("ACK", flush=True)


def kill_trial(kind, workload, rng, initial_docs, delay_range):
    with tempfile.TemporaryDirectory() as temp_dir:
        path = os.path.join(temp_dir, "db.json")
        db = TinyDB(path)
        if workload == "update":
            db.insert_multiple(base_docs(initial_docs))
        db.close()

        process = subprocess.Popen(
            [sys.executable, __file__, "child", kind, workload, path],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        first_ack = threading.Event()
        state = {"acked": 0, "messages": []}

        def read_output():
            assert process.stdout is not None
            for line in process.stdout:
                if line.strip() == "ACK":
                    state["acked"] += 1
                    first_ack.set()
                else:
                    state["messages"].append(line.rstrip())

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        if not first_ack.wait(timeout=30):
            process.kill()
            process.wait()
            reader.join(timeout=5)
            details = "\n".join(state["messages"])
            raise RuntimeError(f"El proceso hijo no confirmó una operación.\n{details}")

        time.sleep(rng.uniform(*delay_range))
        process.kill()
        process.wait(timeout=30)
        reader.join(timeout=5)
        if reader.is_alive():
            raise RuntimeError("No terminó la lectura de la salida del proceso hijo.")

        saved = snapshot(path)
        acked = state["acked"]
        if saved is None:
            return {"result": "corrupt", "acked": acked, "lost": None}

        docs = list(saved.values())
        if workload == "update":
            result = classify_update_state(saved, initial_docs)
            return {
                "result": result,
                "acked": acked,
                "lost": 0 if result == "consistent" else None,
            }

        lost = max(0, acked - len(docs))
        return {"result": "consistent", "acked": acked, "lost": lost}


def run_trials(configs, workload, count, initial_docs, delay_range):
    rng = random.Random(SEED)
    results = {}
    for kind in configs:
        trials = [
            kill_trial(kind, workload, rng, initial_docs, delay_range)
            for _ in range(count)
        ]
        losses = [trial["lost"] for trial in trials if trial["lost"] is not None]
        results[kind] = {
            "trials": count,
            "corrupt": sum(trial["result"] == "corrupt" for trial in trials),
            "incomplete": sum(
                trial["result"] == "incomplete" for trial in trials
            ),
            "mixed": sum(trial["result"] == "mixed" for trial in trials),
            "consistent": sum(
                trial["result"] == "consistent" for trial in trials
            ),
            "max_lost": max(losses) if losses else None,
            "median_lost": statistics.median(losses) if losses else None,
            "trials_with_loss": sum(loss > 0 for loss in losses),
            "median_acked": statistics.median(trial["acked"] for trial in trials),
        }
        print(kind, results[kind], flush=True)
    return results


def environment():
    return {
        "tinydb": tinydb.__version__,
        "python": platform.python_version(),
        "os": platform.platform(),
        "seed": SEED,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["e1", "e2", "e3", "child"])
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("child_args", nargs="*")
    args = parser.parse_args()

    if args.command == "child":
        if len(args.child_args) != 3:
            parser.error("child requiere: almacenamiento carga ruta")
        child(*args.child_args)
        return
    if args.n < 1:
        parser.error("--n debe ser mayor que cero")

    if args.command == "e1":
        results = e1()
    elif args.command == "e2":
        results = run_trials(
            ("json", "atomic"), "update", args.n, 2000, (0.05, 0.6)
        )
    else:
        results = run_trials(
            ("json", "cache1000", "cache10"),
            "insert",
            args.n,
            0,
            (0.3, 1.5),
        )
    results["_environment"] = environment()
    output = Path(f"resultados_{args.command}.json")
    output.write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"Resultados guardados en {output.resolve()}")


if __name__ == "__main__":
    main()
