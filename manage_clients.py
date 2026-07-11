#!/usr/bin/env python3
"""
Client management for the FinMap FOP dashboard (multi-tenant).

Usage:
  python3 manage_clients.py list
  python3 manage_clients.py add <client_name> [--port <port>]
  python3 manage_clients.py remove <client_name>
  python3 manage_clients.py ports
"""

import argparse
import json
import os
import shutil
import sys

CLIENTS_DIR = os.path.join(os.path.dirname(__file__), "clients")
TEMPLATE_DIR = os.path.join(CLIENTS_DIR, "client_template")
BASE_PORT = 8501
RESERVED = {"client_template"}


def list_clients():
    clients = _get_clients()
    if not clients:
        print("No clients.")
        return
    print(f"{'Client':<20} {'Port':<8} {'Config'}")
    print("-" * 60)
    for name in clients:
        port = _get_port(name)
        config = os.path.join(CLIENTS_DIR, name, "fop_config.json")
        has_config = "✓" if os.path.exists(config) else "✗ MISSING"
        print(f"{name:<20} {port:<8} {has_config}")


def add_client(name: str, port: int | None):
    if name in RESERVED:
        print(f"Error: '{name}' is reserved.")
        sys.exit(1)

    client_dir = os.path.join(CLIENTS_DIR, name)
    if os.path.exists(client_dir):
        print(f"Client '{name}' already exists.")
        sys.exit(1)

    shutil.copytree(TEMPLATE_DIR, client_dir)

    if port is None:
        port = _next_free_port()

    env_path = os.path.join(client_dir, ".env")
    with open(env_path, "w") as f:
        f.write(f"FINMAP_BASE_URL=https://api.finmap.online\n")
        f.write(f"FOP_CONFIG_PATH={client_dir}/fop_config.json\n")
        f.write(f"# COOKIE_SECRET is generated automatically on first run\n")

    ports_path = os.path.join(CLIENTS_DIR, "ports.json")
    ports = _load_ports()
    ports[name] = port
    with open(ports_path, "w") as f:
        json.dump(ports, f, indent=2)

    print(f"Client '{name}' created → port {port}")
    print(f"  Directory: {client_dir}")
    print(f"  Edit fop_config.json for this client's needs.")


def remove_client(name: str):
    if name in RESERVED:
        print(f"Error: '{name}' is reserved.")
        sys.exit(1)

    client_dir = os.path.join(CLIENTS_DIR, name)
    if not os.path.exists(client_dir):
        print(f"Client '{name}' not found.")
        sys.exit(1)

    confirm = input(f"Remove client '{name}' and all its data? [y/N] ")
    if confirm.lower() != "y":
        print("Cancelled.")
        return

    shutil.rmtree(client_dir)

    ports = _load_ports()
    ports.pop(name, None)
    with open(os.path.join(CLIENTS_DIR, "ports.json"), "w") as f:
        json.dump(ports, f, indent=2)

    print(f"Client '{name}' removed.")


def show_ports():
    clients = _get_clients()
    if not clients:
        print("No clients.")
        return
    print(f"{'Client':<20} {'Port':<8} {'URL'}")
    print("-" * 60)
    for name in clients:
        port = _get_port(name)
        print(f"{name:<20} {port:<8} http://localhost:{port}")


def _get_clients() -> list[str]:
    if not os.path.exists(CLIENTS_DIR):
        return []
    return sorted(
        d for d in os.listdir(CLIENTS_DIR)
        if os.path.isdir(os.path.join(CLIENTS_DIR, d)) and d not in RESERVED
    )


def _load_ports() -> dict:
    ports_path = os.path.join(CLIENTS_DIR, "ports.json")
    if os.path.exists(ports_path):
        with open(ports_path) as f:
            return json.load(f)
    return {}


def _get_port(name: str) -> int:
    return _load_ports().get(name, BASE_PORT)


def _next_free_port() -> int:
    used = set(_load_ports().values())
    port = BASE_PORT
    while port in used:
        port += 1
    return port


def main():
    parser = argparse.ArgumentParser(description="FinMap FOP dashboard client management")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("list", help="List clients")
    sub.add_parser("ports", help="Client ports")

    p_add = sub.add_parser("add", help="Add a client")
    p_add.add_argument("name", help="Client name (latin, no spaces)")
    p_add.add_argument("--port", type=int, help="Port (default: next free)")

    p_rm = sub.add_parser("remove", help="Remove a client")
    p_rm.add_argument("name", help="Client name")

    args = parser.parse_args()

    if args.cmd == "list":
        list_clients()
    elif args.cmd == "add":
        add_client(args.name, args.port)
    elif args.cmd == "remove":
        remove_client(args.name)
    elif args.cmd == "ports":
        show_ports()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
