# Django Order Processing

Internal application for receiving, heat treating, inspecting and shipping orders. It tracks customers, inbound/outbound trucks, orders, crates, batches and workstation steps. Users work in Django Admin or operational pages with code scanning.

## Features

- Customer-specific durations for six tests in `mm:ss`: deflection, torsion and bending for the entire crate sample; core hardness, surface hardness and case depth per measurement on one screw. The inspector report estimates time by measuring person and measurement day; missing rates contribute zero. Post-rolling and post-straightening deflection count on entry, other tests after inspection completion. For a standard crate with a curvature nonconformity, saving the second bent screw count adds one deflection duration per inspection cycle. See the [Czech calculation rules](docs/manual_prehledy_a_ukazatele.md#orientační-doby-měření).

- Shared OMEGA export with a preview and validation: SPX heat treatment per crate; EUR heat treatment per order and sandblasting summaries grouped by EUR/kg rate. Enabled zinc billing blocks export for all customers. Verify the EUR extension in a test copy of OMEGA first. See the [Czech export manual](docs/manual_export_omega.md).
- XLSX delivery note import with preview, validation and atomic saving; article numbers remain strings.
- Crate states, warehouse positions, priorities, paused items and change history.
- Zinc dispatch records the crates and details for a numbered delivery note. Both the delivery note and the purchase order use current net weights and piece counts from the crates. Operators can add or remove crates before departure. [Czech dispatch and printing guide](docs/manual_bedna.md#44-zinkování-v-zinkovně)
- A specification can select a zinc coating type with a minimum thickness. Purchase rates in EUR per net kg are set by coating type, supplier and length band. Rate history shows the values before and after each edit. [Czech zinc catalog guide](docs/manual_ciselniky.md#typy-a-nákupní-ceny-zinkování)
- The zinc dispatch list can validate all crates and print a purchase order PDF with the same number as the delivery note. It uses saved dispatch data and current purchase rates. [Czech purchase order guide](docs/manual_bedna.md#objednávka-zinkování)
- Occupancy map for positions A–J with distinct colors for confirmed and planned crate placements and a total crate count per position. Planned crates follow the positions and order in the table below; arrow moves refresh both sections through HTMX without reloading the whole page. The position selection grid in Django Admin uses the same status colors. [Loading overview](docs/manual_prehledy_a_ukazatele.md#3-seznam-beden-a-přehled-k-navezení) · [Selecting positions](docs/manual_bedna.md#43-omezení-pro-k_navezeni-a-navezeno).
- Backfill missing billing history from migration 0250 using `doplnit_historii_fakturace`: preview, rollback rehearsal and atomic history-only insertion with no current crate changes. See the [Czech repair guide](docs/oprava_historie_fakturace_0250.md).
- Bulk returns to Received, marking Ready for shipment, zinc dispatch, shipment returns and position moves in the loading overview save data and history atomically, with the acting user and an action description. See the [Czech history guide](docs/manual_bedna.md#82-historie-hromadných-změn).
- Loading confirmation locks and rechecks the complete selection, Received state and pauses. Zinc dispatch requires a saved decision without pending measurement confirmation: Released, QS release with deviation, or Nonconformity for atypical crates with any or no reasons, or standard crates with curvature as the only reason. Shipping services enforce readiness, technological states and pauses themselves; legacy standard crates with paper inspections remain eligible.
- Atypical workflow for returns and standalone operations: a confirmed Received → Inspected action with a reason-free nonconformity decision, optional measurements and per-operation billing exclusions. Saving the inspection updates straightening from post-straightening measurements, otherwise post-heat-treatment measurements. Rolling and straightening in progress are preserved without post-straightening measurements; without either measurement type, any manual state is preserved. See the [Czech manual](docs/manual_bedna.md#atypický-průběh-reklamace-a-samostatné-operace).
- The former Received → Heat treated return action has been removed. Atypical transitions are excluded from processed weight and its related crooked-weight share in the goods flow dashboard; stock summaries still include these crates.
- Quick batch creation for workstations 1–6, crates arranged into rack floors and traveler printing. Crate selection here and in the batch step log searches only crate numbers; an exact match takes precedence over partial matches.
- Batch step logs, workstation transfers and start/end dates and times.
- Camera and reader scanning and operational state changes. Crate movement history in Admin and after scanning shows the loading rack on each batch card and highlights the selected crate. Expand the card to see the batch steps. When blasting is required, confirming heat treatment evaluates blasting from started batch steps and displays a warning before saving if blasting was partial.
- Crate inspection: individual measurements, cleanliness, placement, bent screw counts and release decisions; automatic curvature and cleanliness reasons, mandatory Other reason for NOK placement, restricted release choices and cleared reasons on unconditional release.
- Case depth shows one blank field on first entry. For other tests, the customer’s minimum determines how many blank fields are initially shown. [Czech crate inspection manual](docs/manual_kontrola_beden.md)
- When saving a standard measurement, operators can continue directly to the next available test on the same crate. [Czech crate inspection manual](docs/manual_kontrola_beden.md)
- Finish crate inspection sets the inspected, straightening and blasting states from saved results; post-heat-treatment deflection measurements and evaluation settings are required. For an already inspected crate, saving the output inspection recalculates straightening and blasting without a separate action. Rolling and straightening in progress remain unchanged until post-straightening measurements exist; release restrictions and nonconformity reasons are still evaluated.
- Nonconformity register in Django Admin: a shared snapshot of all current reasons, measurements and requirements on entering nonconformity or adding a reason during nonconformity, with a structured read-only detail; records remain available after the crate is released. See the [Czech manual](docs/manual_evidence_neshod.md).
- A nonconformity release decision blocks readiness for shipment and shipment; inspection and measurements become read-only once a crate is ready for shipment.
- Chemical measurement import from Vanta JSON exports, with preview and processed file archiving.
- Loading, workstation, inspection and nonconformity overviews; production, straightening, crate and truck dashboards with history. **Tok zboží** reports customer totals, and **Přehled kamionů** lists individual incoming and outgoing trucks. [Czech reporting guide](docs/manual_prehledy_a_ukazatele.md#5-přehled-toku-zboží-a-přehled-kamionů)
- Live production map with crate zones, staging positions and open batch steps at each workstation. Crate numbers use the customer colors from Django Admin. [Production map in the Czech manual](docs/manual_prehledy_a_ukazatele.md#mapa-výroby).
- A combined loading and unloading time report under Production reports splits floors, batches and time across 12-hour and 8-hour shifts. Loading uses floor creation history; Unloading and Shot blasting use a uniform estimate over the whole recorded step interval and its actual floor count. Open unloading steps are backfilled after completion; multiple passes of a batch are flagged for review. No new database tables are needed. The original loading table is temporarily available again in the production dashboard for comparison using each whole step's start time. See the [Czech calculation guide](docs/manual_prehledy_a_ukazatele.md#přehled-časů-nakládání-a-vykládání).
- The monthly CSV button exports loaded and unloaded floors for the latest completed shift month, from 06:00 on its first day to 06:00 on the first day of the next month. One row per day includes ten numeric columns for both shift schemes and an evidence status column; UTF-8 BOM, semicolon delimiter and one decimal place.
- The time report and its CSV count the whole closing minute of Loading, Unloading and Shot blasting steps through HH:MM:59.999999. This tolerates sub-minute discrepancies with floor history without changing recorded timestamps or audit records. Reporting days and months still begin and end at exactly 06:00.
- If Loading's closing minute still does not follow the last floor's start, the report and CSV can use the exact historical timestamp of a documented open-to-closed transition. Creating a step already closed and correcting an existing end do not qualify. The report's final status column and the CSV evidence status identify this fallback; production data and history remain unchanged.
- Shipment of orders or selected crates, splitting unfinished crates into another order and adding shipments to an existing outbound truck. The bulk Ready for shipment action is available only with the Inspected filter and accepts only crates in that state.
- PDF crate cards, quality control cards (KKK), batch travelers, delivery notes, certificates and proforma invoices. Filled KKK are supported for all customers; atypical crates also show hardness requirements outside the standard sampling selection.
- Unsaved inspection changes are highlighted in red and block normal departure from checked crates. Measurement edits require confirmation only when evaluation or technological states change; drafts survive navigation to the same crate's measurements.
- Task permissions and auditing through `django-simple-history`. Atypical conversion and manual flag edits require a dedicated `mark_bedna_atypicky_prubeh` permission, separate from inspection and measurement rights; migrations do not assign it to groups automatically.
- Specifications include optional numeric minimum, maximum and QS maximum fields for bending, torsion, surface/core hardness and case depth. `doplnit_meze_predpisu` previews text conversion and writes unambiguous standard limits only with `--apply`, preserving manual and QS values. Inspection evaluation and printing remain unchanged. See the [Czech conversion analysis](docs/analyza_mezi_predpisu.md).
- Per-operation billing uses positive crate flags `fakturovat_*`. Customer defaults for straightening, blasting and zinc coating are copied on creation only; crate overrides are independent. Zinc coating remains metadata without a calculated charge.
- List rates per kg remain independent of billing flags and technological states. Amounts, counts and weights share operation eligibility rules. Proformas and work-in-progress valuation use the customer's rounding mode: HALF_UP on each order's total weight times rate, or on each crate before summing. See the [Czech billing rules](docs/manual_bedna.md#ceníkové-sazby-a-účtované-částky).

The **Přehled kontrolorů** report (`/prehled-kontroloru/`) shows daily counts and per-user totals for the last 30 calendar days, including today, in Europe/Prague time. Only users with at least one completed inspection in that period appear, and all totals include only those users. It counts every completed inspection, including repeat inspections of the same crate after reprocessing, and each nonconformity-to-release transition separately. See the [Czech reporting rules and historical limitations](docs/manual_prehledy_a_ukazatele.md#14-přehled-kontrolorů).

## Local setup on Windows

**PostgreSQL is used both locally and in production.** Prepare a local database and database role. Dependencies are pinned in [requirements.txt](requirements.txt), including Django 5.2, pandas, openpyxl, psycopg and WeasyPrint.

Use the existing `venv`. For a fresh checkout, create it with an available Python interpreter:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create a local `.env` (ignored by Git), replacing the placeholders:

```dotenv
DJANGO_SECRET_KEY=replace-with-your-own-random-secret
DJANGO_DEBUG=True
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
DJANGO_DB_ENGINE=postgres
POSTGRES_DB=orders_local
POSTGRES_USER=orders_local_user
POSTGRES_PASSWORD=your_local_password
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
```

Start your local PostgreSQL server before running Django commands. For the
portable installation under `%LOCALAPPDATA%\pgdev`, follow the
[PowerShell startup steps](README.md#spuštění-přenosného-postgresql) and set
`POSTGRES_PORT=5433` in `.env`.

Run commands from the repository root using its virtual environment:

```powershell
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py createsuperuser
.\venv\Scripts\python.exe manage.py runserver
```

Open `http://127.0.0.1:8000/` or `/admin/`. Staff accounts are redirected from the home page to Admin; other authenticated users see the operational menu. Assign task permissions and populate customer, specification, position and workstation records. Quick batch creation requires an unambiguous workstation of type **Nakládání** (loading).

WeasyPrint also needs system text rendering libraries. If PDF generation fails, check those libraries and static asset loading through `WEASYPRINT_BASEURL` in [settings.py](order_processing/settings.py).

### Database selection

Set `DJANGO_DB_ENGINE=postgres` explicitly for local development. In the current settings, omitting it selects SQLite when `DJANGO_DEBUG=True`, and PostgreSQL otherwise. An explicit engine overrides that fallback.

SQLite (`DJANGO_DB_ENGINE=sqlite`, `db.sqlite3`) is optional; always report its use when validating changes. Migrations that transform existing data must be tested through the complete migration path on PostgreSQL, preferably staging or a restored anonymized production copy. Separate data-changing `RunPython` from later schema alterations on the same table. Schema-only migrations may be handed off after normal local checks on SQLite.

## Documentation

For refreshing local development data on Windows by **replacing the existing
dev database** with a production dump, see the Czech
[production-to-dev restore guide](docs/zalohy.md#přepsání-lokální-dev-databáze-produkčním-dumpem).

User manuals are in Czech:

Active staff users can open the manuals from **Návody a dokumentace** at the
bottom of the Admin menu. Opening a manual from the Admin starts a new tab
(`/admin/navody/<name>/`); once reading documentation, menu links and related
manuals navigate within that tab. Pages include a table of contents and links
to sections. No model permissions are required to read documentation.
The pages read the repository files directly; retain `docs/` and `README.md`
when deploying and edit those files to update the documentation.

| Topic | Manual |
| --- | --- |
| Printable guide from receipt to shipment | [Operational quick reference](docs/provozni_tahak.md) |
| Batch workstation steps, inspection and completion | [Batch production workflow](docs/manual_pruchod_sarze.md) |
| Crates, states, actions and scanning | [Crates](docs/manual_bedna.md) |
| Loading a batch, rack floors and traveler printing | [Quick batch creation with crates](docs/manual_rychle_zalozeni_sarze.md) |
| Measurements, release and nonconformities | [Crate inspection](docs/manual_kontrola_beden.md) |
| Customers, quality settings, specifications, prices and workstations | [Reference data and customer settings](docs/manual_ciselniky.md) |
| Receipt errors, production and measurement corrections, shipment returns | [Exceptional situations and corrections](docs/manual_mimoradne_situace.md) |
| Crate, inspection and batch states, automatic updates and blockers | [States and automatic rules](docs/manual_stavy_a_pravidla.md) |
| Actual groups and permissions from the production dump dated 17 November 2026, and access management | [Roles and permissions](docs/manual_role_a_opravneni.md) |
| Dashboard metrics, calculations and differences between current and historical data | [Dashboards and metric definitions](docs/manual_prehledy_a_ukazatele.md) |
| Order receipt, completeness and shipment | [Orders](docs/manual_zakazka.md) |
| Truck imports, receipt, shipment and documents | [Trucks](docs/manual_kamion.md) |
| Batch steps, logs and transfers | [Batch step log](docs/manual_denik_pece.md) |
| Application overview | [Presentation](docs/prezentace.md) |
| Permissions, auditing and deployment settings | [Security](docs/security.md) |

## Imports and printing

For SPX, enter FAUF using **Doplnit FAUF** in the inbound or outbound truck details.
The same view lets you edit **LE-Nummer**, the customer's crate number.
SPX XLSX imports also accept optional `FAUF` and `LE-Nummer` columns on each
crate's upper row. Legacy files remain supported and leave those fields empty.
LE-Nummer remains text, preserving leading zeros. Both values appear in the
preview; invalid FAUF values and LE numbers longer than 20 characters prevent
import. See the [SPX format](docs/manual_kamion.md#import-spx-včetně-údajů-z-karet-beden).
The delivery note prints FAUF after `Beleg-Nr.`
and omits the former container column. Missing values show a warning with an
option to continue to PDF. See the Czech [truck manual](docs/manual_kamion.md)
for the workflow and permissions.

Start XLSX import for exactly one inbound truck without orders. Review the preview before confirming. Customer strategies (such as EUR and SPX) define the file layout. `EXCEL_UPLOAD_MAX_SIZE_MB` controls file size (10 MB by default); the uploaded file is retained between preview and confirmation.

For Eurotec imports, each order gets the highest priority found in its crate notes. `sehr eilig` sets P1 and `eilig` sets P2. Both values appear in the preview's **Priorita** (Priority) column. See the [truck manual](docs/manual_kamion.md#8-import-zakázek-z-excelu).

Chemical import is a separate action for an inbound truck with crates. It reads JSON files from `CHEMISTRY_INCOMING_DIR`, checks Vanta export availability and archives processed files to `CHEMISTRY_ARCHIVE_DIR`. See the [truck manual](docs/manual_kamion.md).

Printing actions depend on selected objects, filters and permissions. Blank KKK and filled KKK are separate actions; filled KKK support all customers. The quick batch overview provides a traveler print preview; the crates to be moved overview has dedicated print and PDF outputs.

The **Vytisknout certifikát 3.1 kamionu výdej – SPX** action covers only standard crates in each outbound order portion. Surface hardness, core hardness and deflection use the first values from up to three standard crates, printed vertically. Bending and torsion show OK based on current nonconformities across all standard crates in that portion. QS release with deviation also gives OK. QS deviations appear in English below the conformity statement, grouped by reason. Relevant nonconformities or missing required measurements block printing. The manual entry action is hidden and previously entered values are retained. See the [truck manual](docs/manual_kamion.md#certifikát-31-výdeje-spx-z-měření-beden).

The inbound truck crate weight checklist shows the calculated gross weight and leaves space to record the measured value. It skips crates that have already shipped. See the [truck manual](docs/manual_kamion.md#seznam-beden-ke-kontrole-hmotnosti).

The customer setting **Kontrola kvality → Vyplněné KKK po zakázkách** changes outbound truck printing to a ZIP containing one PDF per order record. PDF filenames use **Artikl / Zakázka**, for example `45001234.pdf`; duplicate names include the order ID. The default remains a single combined PDF. Crate and order overview actions still produce a combined PDF. See the [truck manual](docs/manual_kamion.md#6-hromadné-akce-v-kamionadmin).

Filled KKK cards use a green release background for both unconditional release and QS release with deviation, and red for nonconformity. Internal QS release highlighting remains orange.

For SPX, filled KKK cards also print the crate's production order, when present, with the German-only label **Beleg-Nr.** below the crate numbers and above its position / total crate count in the order. They print **OK** for recorded torsion measurements when released, including QS release with deviation. Original measurements remain stored; torsion limits from the specification are not evaluated yet.

Inspection completion, corrections to checked crates and setting the checked state in Admin require a complete inspection consistent with current measurements and limits. Bulk marking as checked has been removed. Pending measurement confirmation blocks shipment readiness and shipment on the server.

Every crate requires at least one saved bending and one saved torsion measurement before inspection completion. The same server validation applies in Admin and when saving corrections to checked crates; the inspection page explains which test is missing.

Empty deflection tests after rolling and straightening appear only after a nonconforming heat-treatment result; saved results remain visible. Saved straightening measurements lock further edits to heat-treatment deflection, including direct server requests.

## Project structure

- `order_processing/`: settings, root URLs and middleware.
- `orders/`: models, admin, actions, filters, forms, views and import strategies.
- `orders/services/`: shipping, PDF, measurements, chemical import and history.
- `orders/tests/`: model, form, action, admin and workflow tests.
- `orders/management/commands/`: operational commands, including `rozpracovanost`.
- `templates/`, `orders/templates/`: admin, operational and print templates.
- `orders/static/`: source assets; `staticfiles/`: `collectstatic` output.
- `deploy/`: supporting scripts, including Vanta export synchronization.
- `docs/`: user and operational documentation.

## Checks and tests

```powershell
.\venv\Scripts\python.exe manage.py check
.\venv\Scripts\python.exe manage.py test
```

Use PostgreSQL for normal tests. Django creates a separate test database; the database role needs `CREATEDB`. Validate permissions, state transitions, input validation and concurrent edits when changing a workflow.

Run the crate selection and code parsing JavaScript tests with Node.js, without extra dependencies: `node orders/tests/js/test_bedna_selection.js`.

## Deployment

For hourly PostgreSQL production backups with three-day retention, use
[deploy/backup-orders.sh](deploy/backup-orders.sh). See the Czech
[backup setup guide](docs/zalohy.md) for credentials, cron and restore checks.

Set `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=False`, `DJANGO_ALLOWED_HOSTS` and PostgreSQL credentials. Configure `DJANGO_CSRF_TRUSTED_ORIGINS` for the deployment and ensure the reverse proxy controls `X-Forwarded-Proto`. Production settings enable secure cookies and HTTPS redirection by default. HSTS is configured separately and defaults to a duration of 0.

Back up the database, apply migrations, run `collectstatic` and `check --deploy`, and serve the application through a WSGI/ASGI server and reverse proxy. See [security settings](docs/security.md).

## License

GNU General Public License v3.0 (GPL-3.0), see [LICENSE](LICENSE).
