"""Build the four private C11 row kernels. This module does not load a model."""
import ctypes
from hashlib import sha256
from pathlib import Path
import subprocess

SOURCE = Path(__file__).resolve().with_suffix(".c")
METHODS = ("ordered", "lanes16", "neumaier", "binary64")
FLAGS = ("-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off", "-Wall", "-Wextra",
         "-Wpedantic", "-Werror")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def build(directory):
    lib = directory/"rows.so"
    subprocess.run(["gcc", *FLAGS, "-shared", "-fPIC", SOURCE, "-o", lib],
                   check=True, timeout=60)
    matrix = ctypes.CDLL(str(lib)).reduce_matrix
    matrix.argtypes = [ctypes.c_void_p]*3 + [ctypes.c_uint32]*3
    matrix.restype = ctypes.c_int
    return matrix
