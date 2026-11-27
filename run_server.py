"""Launcher for the studio-one-file MCP server (avoids -m flag parsing issues)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from songfile.mcp_server import main

if __name__ == "__main__":
    main()
