"""LLM'in yazdığı SQL'i çalıştırmadan önce doğrulayan katman.

Bu modül ikinci savunma hattıdır. Birincisi veritabanı rolüdür (`mcp_reader`):
salt okuma işlemi, kolon düzeyinde yetki ve zaman aşımı. Guard atlatılsa bile
rol veri değiştiremez. Guard'ın görevi, zararlı ya da kapsam dışı sorguları
veritabanına hiç ulaşmadan, LLM'in düzeltebileceği açık bir mesajla reddetmektir.

Önemli tasarım kararı: çalıştırılan SQL, kullanıcının gönderdiği metin değil,
doğrulanmış AST'den yeniden üretilen metindir. Böylece sqlglot ile PostgreSQL'in
aynı metni farklı yorumlamasından doğabilecek atlatmalar kapanır.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


class SqlRejected(ValueError):
    """Sorgu güvenlik kurallarına uymuyor. Mesaj LLM'e olduğu gibi gösterilir."""


def _expression_types(names: Iterable[str]) -> tuple[type[exp.Expr], ...]:
    # sqlglot sürümleri arasında sınıf adları değişebildiği için var olanları topla.
    return tuple(getattr(exp, name) for name in names if isinstance(getattr(exp, name, None), type))


# Sorgunun herhangi bir yerinde (ör. CTE içinde) görülürse reddedilen düğümler.
_FORBIDDEN_NODES = _expression_types(
    [
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable",
        "Command", "Into", "Lock", "Copy", "Set", "Transaction", "Commit", "Rollback",
        "TruncateTable", "Grant", "Revoke", "LoadData", "Use", "Attach", "Detach",
    ]
)  # fmt: skip

_FORBIDDEN_NODE_MESSAGES = {
    "Into": "SELECT ... INTO tablo oluşturur; izin verilmez.",
    "Lock": "FOR UPDATE/SHARE gibi satır kilitleri kullanılamaz.",
}

# Sunucu durumunu okuyan/değiştiren, dosya sistemine erişen veya metinden SQL çalıştıran fonksiyonlar.
_DENIED_FUNCTION_PREFIXES = (
    "pg_", "lo_", "dblink", "query_to_", "table_to_", "cursor_to_", "schema_to_", "database_to_",
)  # fmt: skip
_DENIED_FUNCTIONS = frozenset(
    {"set_config", "current_setting", "nextval", "setval", "currval", "lastval", "txid_current"}
)


@dataclass(frozen=True)
class GuardedQuery:
    """Doğrulanmış ve çalıştırılmaya hazır sorgu."""

    sql: str
    """AST'den üretilmiş, LIMIT uygulanmış SQL. Çalıştırılacak olan budur."""
    tables: frozenset[str]
    """Sorgunun okuduğu tablolar (CTE adları hariç)."""
    max_rows: int
    """İstemciye döndürülecek en fazla satır."""


class SqlGuard:
    def __init__(self, *, schema: str, allowed_tables: Iterable[str], hard_max_rows: int = 1000) -> None:
        self.schema = schema.lower()
        self.allowed_tables = frozenset(t.lower() for t in allowed_tables)
        self.hard_max_rows = hard_max_rows

    def check(self, sql: str, *, max_rows: int) -> GuardedQuery:
        if not sql or not sql.strip():
            raise SqlRejected("Boş sorgu.")
        max_rows = max(1, min(max_rows, self.hard_max_rows))

        tree = self._parse_single(sql)
        if not isinstance(tree, exp.Query):
            kind = type(tree).__name__.upper()
            raise SqlRejected(f"Yalnızca SELECT sorgularına izin verilir (gönderilen: {kind}).")

        self._reject_forbidden_nodes(tree)
        self._reject_denied_functions(tree)
        tables = self._check_tables(tree)
        tree = self._apply_limit(tree, fetch_limit=max_rows + 1)

        # comments=False: yorumlar çalıştırılan metne taşınmaz (gizli içerik ve log kirliliği olmasın).
        return GuardedQuery(sql=tree.sql(dialect="postgres", comments=False), tables=tables, max_rows=max_rows)

    # -- adımlar ---------------------------------------------------------------------------------------

    @staticmethod
    def _parse_single(sql: str) -> exp.Expr:
        try:
            statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
        except (ParseError, TokenError) as e:
            raise SqlRejected(f"SQL ayrıştırılamadı: {_first_line(str(e))}") from e
        if len(statements) != 1:
            raise SqlRejected(f"Tek seferde yalnızca bir SQL ifadesi çalıştırılabilir ({len(statements)} bulundu).")
        return statements[0]

    @staticmethod
    def _reject_forbidden_nodes(tree: exp.Expr) -> None:
        for node in tree.find_all(*_FORBIDDEN_NODES):
            name = type(node).__name__
            raise SqlRejected(
                _FORBIDDEN_NODE_MESSAGES.get(name)
                or f"Sorgu izin verilmeyen bir işlem içeriyor ({name.upper()}). Yalnızca okuma yapılabilir."
            )

    @staticmethod
    def _reject_denied_functions(tree: exp.Expr) -> None:
        for func in tree.find_all(exp.Func):
            for name in _function_names(func):
                if name in _DENIED_FUNCTIONS or name.startswith(_DENIED_FUNCTION_PREFIXES):
                    raise SqlRejected(f"{name}() fonksiyonu güvenlik nedeniyle kullanılamaz.")

    def _check_tables(self, tree: exp.Expr) -> frozenset[str]:
        cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        used: set[str] = set()
        for table in tree.find_all(exp.Table):
            if not isinstance(table.this, exp.Identifier):
                continue  # generate_series(...) gibi tablo fonksiyonları; fonksiyon kontrolünden geçti
            name, schema = table.name.lower(), table.db.lower()
            if table.catalog:
                raise SqlRejected("Veritabanı adıyla nitelenmiş tablo adları kullanılamaz.")
            if not schema and name in cte_names:
                continue
            if schema and schema != self.schema:
                raise SqlRejected(f"Yalnızca '{self.schema}' şemasındaki tablolar sorgulanabilir ('{schema}' değil).")
            if name not in self.allowed_tables:
                allowed = ", ".join(sorted(self.allowed_tables))
                raise SqlRejected(f"'{name}' tablosuna erişim yok. Sorgulanabilir tablolar: {allowed}.")
            used.add(name)
        return frozenset(used)

    @staticmethod
    def _apply_limit(tree: exp.Query, *, fetch_limit: int) -> exp.Query:
        """LIMIT yoksa ekler; varsa ve sınırdan büyükse sınıra indirir.

        fetch_limit = max_rows + 1: bir fazla satır çekip sonucun kesilip kesilmediğini anlarız.
        """
        user_limit = _literal_limit(tree)
        if user_limit is not None and user_limit <= fetch_limit:
            return tree
        if isinstance(tree, exp.Subquery):
            # "(SELECT ...)" kökü: dışına sarmak yerine içteki sorguya uygula.
            inner = tree.unnest()
            if isinstance(inner, exp.Query):
                return SqlGuard._apply_limit(inner, fetch_limit=fetch_limit)
        return tree.limit(fetch_limit)


def _literal_limit(tree: exp.Expr) -> int | None:
    limit = tree.args.get("limit")
    if isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal) and limit.expression.is_int:
        return int(limit.expression.this)
    return None


def _function_names(func: exp.Func) -> set[str]:
    if isinstance(func, exp.Anonymous):
        return {func.name.lower()}
    return {name.lower() for name in type(func).sql_names()}


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else text
