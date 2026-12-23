"""Project-level summary shared by the import and native-read routes.

Both `/api/import-project` (uploaded files) and
`/api/native/config-files/read` (files read from the printer host) returned a
byte-cloned `project` summary block that had drifted: only the native copy
guarded an empty project. `build_project_summary(configs)` is the single
builder (D-08).
"""
from __future__ import annotations

from typing import Any

from parser.config_parser import ConfigFile


def build_project_summary(configs: dict[str, ConfigFile]) -> dict[str, Any]:
    """Summarize a parsed config project for the API response.

    main_file: "printer.cfg" when present, else the file with the most
        [include] directives; None for an empty project.
    mcus: every [mcu] section across files, un-commented params only.
    includes: the main file's [include] directives resolved by basename
        against the loaded filenames (non-included files do not match).
    file_count: number of loaded files.
    """
    main_file = "printer.cfg" if "printer.cfg" in configs else None
    if not main_file and configs:
        main_file = max(configs.keys(), key=lambda fn: len(configs[fn].includes))

    mcus = []
    for filename, config in configs.items():
        for sec in config.sections:
            if sec.section_type == "mcu":
                mcus.append({
                    "name": sec.section_name or "",
                    "file": filename,
                    "params": {p.key: p.value for p in sec.params if not p.is_commented_out},
                })

    resolved_includes = []
    if main_file and main_file in configs:
        for inc in configs[main_file].includes:
            inc_basename = inc.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            matched = inc_basename in configs
            resolved_includes.append({
                "path": inc,
                "resolved": matched,
                "filename": inc_basename if matched else None,
            })

    return {
        "main_file": main_file,
        "mcus": mcus,
        "includes": resolved_includes,
        "file_count": len(configs),
    }
