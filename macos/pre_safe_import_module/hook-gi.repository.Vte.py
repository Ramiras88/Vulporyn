"""Vte is provided by GI at runtime; make its collection hook reachable."""


def pre_safe_import_module(api):
    api.add_runtime_module(api.module_name)