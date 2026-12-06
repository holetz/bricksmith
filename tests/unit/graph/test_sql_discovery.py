"""Static discovery keeps the literal SQL of SQL objects, never importing the project."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

from bricksmith.tasks.discovery import Discovery, discover
from bricksmith.tasks.project import load_project
from bricksmith.tasks.sqltext import DYNAMIC

if TYPE_CHECKING:
    from pathlib import Path


def found(root: Path, files: dict[str, str]) -> Discovery:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return discover(load_project(root))


def texts(discovery: Discovery) -> dict[str, list[str]]:
    return {item.declaration.name: [site.text.strip() for site in item.sql] for item in discovery.definitions}


def test_literal_text_forms_are_collected(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/plain.py": """
            from bricksmith.tasks import View

            class Plain(View):
                def build(self, ctx):
                    return "SELECT * FROM a"
        """,
        "catalogs/main/s/bound.py": """
            import textwrap
            from bricksmith.tasks import MaterializedView

            QUERY = "SELECT * FROM shared_t"

            class Bound(MaterializedView):
                def build(self, ctx):
                    sql = textwrap.dedent('''
                        SELECT * FROM b
                    ''')
                    return sql + " WHERE x = 1"

            class FromConstant(MaterializedView):
                def build(self, ctx):
                    return QUERY
        """,
        "catalogs/main/s/fn.py": """
            from bricksmith.tasks import SqlFunction

            class Net(SqlFunction):
                params = "amount DECIMAL(10,2)"
                returns = "DECIMAL(10,2)"

                def build(self, ctx):
                    return f"amount * {ctx.rate} FROM {ctx.schema}.t".format()
        """,
        "catalogs/main/s/computed.py": """
            from bricksmith.tasks import View

            class Computed(View):
                def build(self, ctx):
                    return ctx.helper()
        """,
        "catalogs/main/s/notsql.py": """
            from bricksmith.tasks import Task

            class Other(Task):
                def run(self, ctx):
                    return "SELECT * FROM a"
        """,
    }
    result = texts(found(tmp_path, files))
    assert result["plain"] == ["SELECT * FROM a"]
    assert [" ".join(text.split()) for text in result["bound"]] == ["SELECT * FROM b WHERE x = 1"]
    assert result["from_constant"] == ["SELECT * FROM shared_t"]
    assert result["net"] == [f"amount * {DYNAMIC} FROM {DYNAMIC}.t"]
    assert result["computed"] == []
    assert result["other"] == []


def test_the_site_names_the_file_and_line(tmp_path: Path) -> None:
    files = {
        "catalogs/main/s/v.py": """
            from bricksmith.tasks import View

            class V(View):
                def build(self, ctx):
                    return "SELECT 1"
        """
    }
    (site,) = found(tmp_path, files).definitions[0].sql
    assert (site.path, site.line) == ("catalogs/main/s/v.py", 6)
