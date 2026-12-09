# SPDX-License-Identifier: GPL-2.0-or-later

uml_add_tooling_test(
    NAME gaming-diagnostics
    COMMAND ${Python3_EXECUTABLE} -B -m unittest discover
        -s ${PROJECT_SOURCE_DIR}/tests/tooling/gaming -p "test_*.py"
    LABELS gaming;diagnostics
    TIMEOUT 30)
