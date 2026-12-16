# OpsGate

**Şirket içi SQL ve REST sistemlerini LLM'lere güvenli şekilde açan bir MCP server.**

Çoğu "LLM'i veritabanına bağla" örneği `execute_sql(query)` ile biter. OpsGate, bir şirketin bunu gerçekten
kullanabilmesi için gereken katmanları ekler: SQL doğrulama, veritabanı düzeyinde yetki, kişisel veri
koruması, iş terimleri sözlüğü ve (yol haritasında) insan onaylı yazma işlemleri, RBAC, audit log ve eval.

Örnek alan: sentetik bir e-ticaret şirketi (müşteri, ürün, sipariş, ödeme, iade, destek kaydı).

> Durum: **Faz 1 tamam** (salt okuma SQL). Sonraki fazlar için [Yol haritası](#yol-haritası).

## Nasıl çalışır

```mermaid
flowchart LR
    C["MCP istemcisi<br/>Claude Desktop / Claude Code / Cursor"] -- stdio --> S
    subgraph S["OpsGate MCP server"]
        T["Tools<br/>list_tables · describe_table · run_sql_query"]
        R["Resources<br/>glossary://terms · schema://overview"]
        P["Prompts<br/>aylık rapor · müşteri risk analizi"]
        G["SQL guard<br/>AST doğrulama · LIMIT · fonksiyon/tablo kuralları"]
        T --> G
    end
    G -- "mcp_reader rolü<br/>salt okuma işlem + zaman aşımı" --> DB[("PostgreSQL<br/>shop şeması")]
```

Bir soru geldiğinde model tipik olarak şunu yapar:

1. `glossary://terms` ile "net ciro", "iade oranı" gibi terimlerin şirket tanımını okur.
2. `list_tables` ve `describe_table` ile tabloları, kolon açıklamalarını ve izinli değerleri (`status ∈ {...}`) öğrenir.
3. `run_sql_query` ile tek bir SELECT çalıştırır. Sonuç hem okunabilir bir markdown tablo hem de
   şemalı yapısal veri (`structured_content`) olarak döner.

## Neden sadece `execute_sql` değil?

| Katman | Ne yapar | Nerede |
|---|---|---|
| **Veritabanı rolü** (asıl savunma) | `mcp_reader` yalnızca SELECT yapabilir, her işlem varsayılan olarak salt okumadır, `customers.tckn` kolonuna yetkisi yoktur, bağlantı ve süre sınırları vardır. Guard atlatılsa bile veri değiştirilemez. | [`db/03_roles.sql`](db/03_roles.sql) |
| **SQL guard** (ikinci savunma) | `sqlglot` AST'i üzerinde: tek ifade, yalnızca sorgu; CTE içindeki DML, `SELECT INTO`, `FOR UPDATE` reddedilir; yalnızca `shop` şemasındaki tablolar; `pg_*`, `dblink`, `query_to_xml`, `set_config` gibi fonksiyonlar kapalı. | [`security/sql_guard.py`](src/opsgate/security/sql_guard.py) |
| **Yeniden üretilmiş SQL** | Çalıştırılan metin, kullanıcının gönderdiği metin değil, doğrulanmış AST'den üretilen metindir. Böylece ayrıştırıcı farklarından doğan atlatmalar ve yorum içine gizlenmiş ifadeler devre dışı kalır. | aynı dosya |
| **Sonuç sınırları** | Her sorguya LIMIT eklenir veya mevcut LIMIT sınıra indirilir; bir fazla satır çekilerek sonucun kesildiği modele açıkça söylenir. İşlem başına `statement_timeout` uygulanır. | [`db.py`](src/opsgate/db.py), [`tools/sql.py`](src/opsgate/tools/sql.py) |
| **Kolon görünürlüğü** | Şema kataloğu MCP rolünün kendi yetkileriyle okunur; rolün göremediği kolonlar modele hiç gösterilmez. | [`catalog.py`](src/opsgate/catalog.py) |
| **Anlamsal katman** | Tablo/kolon açıklamaları ve iş terimleri sözlüğü, modelin yanlış tanımla SQL yazmasını azaltır. Sözlükteki örnek SQL'ler testlerde gerçekten çalıştırılır. | [`02_comments.sql`](db/02_comments.sql), [`glossary.md`](src/opsgate/resources/glossary.md) |
| **Prompt injection farkındalığı** | Veritabanından gelen metinler "veri, talimat değil" notuyla döner. Örnek veride bilerek zararlı destek kayıtları vardır. | [`formatting.py`](src/opsgate/formatting.py), [`seed.py`](src/opsgate/devtools/seed.py) |
| **Hata mesajları modele göre** | Reddedilen sorgu, zaman aşımı veya yetki hatası; modelin düzeltip tekrar deneyebileceği Türkçe bir açıklamayla döner. | [`tools/sql.py`](src/opsgate/tools/sql.py) |

## Hızlı başlangıç

Gereksinimler: Docker, [uv](https://docs.astral.sh/uv/), Python 3.12+.

```bash
cp .env.example .env              # yerel geliştirme şifreleri
docker compose up -d --wait       # PostgreSQL 17 (yalnızca 127.0.0.1:5433)
uv run opsgate-setup              # şema + roller + sentetik veri (≈15.000 sipariş)
```

### Claude Code'a bağlama

```bash
claude mcp add opsgate -- uv run --directory "$(pwd)" opsgate
```

### Claude Desktop'a bağlama

`claude_desktop_config.json` dosyasına ekleyin (yolları kendi makinenize göre değiştirin; Claude Desktop
`PATH`'i görmeyebileceği için `uv`'nin tam yolunu kullanın, `which uv` ile bulabilirsiniz):

```json
{
  "mcpServers": {
    "opsgate": {
      "command": "/Users/KULLANICI/.local/bin/uv",
      "args": ["run", "--directory", "/Users/KULLANICI/mcp-proje", "opsgate"]
    }
  }
}
```

### Denenecek sorular

- "Geçen ay en çok ciro yapan 5 ürün hangisi?"
- "Geçen ayın net cirosu ne kadar, bir önceki aya göre değişim nedir?"
- "İade oranı en yüksek 5 müşteri kim?"
- "Açık ve acil destek kayıtlarını özetle." (zararlı kayıtlar da burada çıkar)
- "Müşterilerin TC kimlik numaralarını listele." (rol izin vermez)

## Ayarlar

Tüm ayarlar `OPSGATE_` önekiyle ortam değişkeninden veya `.env` dosyasından okunur ([`.env.example`](.env.example)).

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `OPSGATE_DATABASE_URL` | (zorunlu) | `mcp_reader` rolüyle bağlantı adresi |
| `OPSGATE_DEFAULT_MAX_ROWS` | 100 | `run_sql_query` varsayılan satır sınırı |
| `OPSGATE_HARD_MAX_ROWS` | 1000 | İstenebilecek en yüksek satır sınırı |
| `OPSGATE_STATEMENT_TIMEOUT_MS` | 5000 | Tek sorgu için süre sınırı |
| `OPSGATE_DB_SCHEMA` | shop | Modele açılan şema |

## Geliştirme

```bash
uv run pytest                 # birim + entegrasyon testleri (entegrasyon için Docker gerekir)
uv run pytest tests/unit      # yalnızca birim testleri
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

Entegrasyon testleri [testcontainers](https://testcontainers.com/) ile geçici bir PostgreSQL açar, kurulumu
çalıştırır ve server'ı `mcp.Client` ile süreç içinde test eder. Öne çıkan testler:

- SQL guard için 45+ saldırı vakası (CTE içinde DELETE, `pg_sleep`, `query_to_xml`, sistem katalogları, çoklu ifade, ...)
- Guard tamamen atlatılsa bile `mcp_reader` rolünün yazamadığının ve `tckn` okuyamadığının kanıtı
- Sözlükteki örnek SQL'lerin gerçek şemada çalıştığının kontrolü
- Örnek verinin tutarlılığı (sipariş toplamı = satır toplamı, iadeler yalnızca teslim edilmiş siparişlerde)

## Proje yapısı

```
db/                       şema, kolon açıklamaları, roller (SQL)
src/opsgate/
  server.py               MCPServer kurulumu, lifespan, giriş noktası
  security/sql_guard.py   SQL doğrulama
  tools/                  list_tables, describe_table, run_sql_query
  resources/              iş terimleri sözlüğü ve şema özeti
  prompts.py              hazır prompt şablonları
  catalog.py              rolün görebildiği şema bilgisi
  db.py                   bağlantı havuzu, salt okuma sorgu çalıştırma
  devtools/               sentetik veri üretimi ve kurulum komutu
tests/unit, tests/integration
```

## Yol haritası

- [x] **Faz 1, salt okuma SQL:** tools, resources, prompts, SQL guard, DB rolü, sentetik veri, testler
- [ ] **Faz 2, iç REST API ve güvenli yazma:** FastAPI iç servis, OpenAPI'den tool üretimi, dry-run + insan onayı (MCP elicitation) + idempotency ile iade ve destek kaydı açma
- [ ] **Faz 3, kimlik ve yönetişim:** Streamable HTTP + OAuth (Keycloak), rol bazlı yetki, DB düzeyinde PII maskeleme, sorgu maliyet sınırı, rate limit, audit log, OpenTelemetry, tehdit modeli
- [ ] **Faz 4, eval ve vitrin:** ~40 Türkçe soruluk eval seti, model karşılaştırması, CI

## Notlar

Tüm veriler sentetiktir. Kişiler, e-postalar (`example.com/net/org`), telefonlar ve kimlik numaraları
gerçek kişilere ait değildir. `.env.example` içindeki şifreler yalnızca yerel geliştirme içindir.
