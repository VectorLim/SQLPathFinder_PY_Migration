"""Shared access to the SOIMS database account."""

import os


def creds():
    username, password = os.getenv("username"), os.getenv("password")
    if username and password:
        os.environ[username.split("\\")[-1]] = password
    return {"username": username, "password": password}


def sql_in_list(values, predicate):
    items = ["'" + str(v).replace("'", "''") + "'" for v in values.dropna().unique()]
    chunks = ("(" + ", ".join(items[i : i + 1000]) + ")" for i in range(0, len(items), 1000))
    return f" OR {predicate} ".join(chunks) or "(NULL)"
