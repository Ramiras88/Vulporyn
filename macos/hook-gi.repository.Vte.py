from PyInstaller.utils.hooks.gi import GiModuleInfo


def hook(hook_api):
    info = GiModuleInfo('Vte', '2.91', hook_api=hook_api)
    if not info.available:
        raise RuntimeError('Vte 2.91 not available')
    binaries, data, imports = info.collect_typelib_data()
    hook_api.add_binaries(binaries)
    hook_api.add_datas(data)
    hook_api.add_imports(*imports)
