#!/usr/bin/env python3
"""Start the TwinForge web console:  python app.py  ->  http://localhost:8000"""

import argparse

from twinforge.server import serve

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="TwinForge web console")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    serve(a.host, a.port)
