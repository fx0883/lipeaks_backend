import csv
import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from moyun.models import HskSyllabusItem
from moyun.services.tenant import get_moyun_tenant

ALLOWED_FILE_COLUMNS = {
    "hsk30.csv": ["ID", "Simplified", "Traditional", "Pinyin", "POS", "Level", "WebNo", "WebPinyin", "OCR"],
    "hsk30-chars.csv": ["Hanzi", "Level", "WritingLevel", "Traditional", "Freq"],
    "hsk30-grammar.csv": ["No", "Level", "Group", "Category", "Details", "Content"],
}

ALLOWED_COMPLETE_JSON_TOP = {"simplified", "radical", "level", "frequency", "pos", "forms"}
ALLOWED_COMPLETE_JSON_FORM = {"traditional", "transcriptions"}
ALLOWED_COMPLETE_JSON_TRANS = {"pinyin", "numeric", "bopomofo"}
FORBIDDEN_KEYS_LOWER = frozenset({"cedict", "meanings", "allset", "classifiers", "variants", "examples", "example"})
FORBIDDEN_SUBSTRINGS = (
    "cedict",
    "resources.allsetlearning.com",
    "allset",
    "cc-by-nc",
    "complete.min.json",
    "chinesetest.cn/standards",
)


def _parse_band(raw_level: str) -> tuple[str, int]:
    val = (raw_level or "").strip()
    if val in ("1", "2", "3", "4", "5", "6"):
        return val, int(val)
    if val in ("7-9", "7–9", "7"):
        return "7-9", 7
    raise CommandError(f"Unexpected HSK band level value: {raw_level!r}")


def _assert_no_forbidden_keys(keys, source_name: str) -> None:
    bad = [k for k in keys if str(k).strip().lower() in FORBIDDEN_KEYS_LOWER]
    if bad:
        raise CommandError(f"Forbidden column/key(s) {bad} detected in {source_name}; aborting import.")


def _assert_no_forbidden_text(raw_text: str, source_name: str) -> None:
    low = raw_text.lower()
    for pat in FORBIDDEN_SUBSTRINGS:
        if pat in low:
            raise CommandError(f"Blacklisted provenance marker {pat!r} detected in {source_name}; aborting.")


class Command(BaseCommand):
    help = "Import stripped MIT GF0025-2021 syllabus files (ivankra/hsk30 CSVs or uncompressed complete.json)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir",
            type=str,
            default=str(Path(settings.BASE_DIR) / "moyun" / "fixtures" / "hsk30_clean"),
            help="Directory containing stripped MIT hsk30.csv, hsk30-chars.csv, hsk30-grammar.csv.",
        )
        parser.add_argument(
            "--complete-json",
            type=str,
            default="",
            help="Optional path to uncompressed drkameleon/complete-hsk-vocabulary complete.json (rejects complete.min.json).",
        )
        parser.add_argument("--syllabus-version", type=str, default="gf0025-2021")
        parser.add_argument("--source-repo", type=str, default="ivankra/hsk30")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        version = options["syllabus_version"].strip()
        source_repo = options["source_repo"].strip()
        dry_run = options["dry_run"]
        complete_json_path = (options.get("complete_json") or "").strip()

        if complete_json_path:
            self._import_complete_json(tenant, Path(complete_json_path), version, dry_run)
            return

        src_dir = Path(options["source_dir"])
        if not src_dir.is_dir():
            raise CommandError(f"Source directory not found: {src_dir}")

        pending: list[HskSyllabusItem] = []
        imported_kinds: set[str] = set()

        for fname, allowed_cols in ALLOWED_FILE_COLUMNS.items():
            fpath = src_dir / fname
            if not fpath.is_file():
                continue
            raw_bytes = fpath.read_bytes()
            raw_text = raw_bytes.decode("utf-8-sig")
            _assert_no_forbidden_text(raw_text, fname)
            reader = csv.DictReader(raw_text.splitlines())
            headers = reader.fieldnames or []
            _assert_no_forbidden_keys(headers, fname)
            unexpected = [h for h in headers if h not in allowed_cols]
            if unexpected:
                raise CommandError(f"Unexpected non-whitelisted columns {unexpected} in {fname}; aborting.")
            if fname == "hsk30-chars.csv" and "Hanzi" not in headers:
                raise CommandError("hsk30-chars.csv missing required primary column 'Hanzi'.")

            sha_short = hashlib.sha256(raw_bytes).hexdigest()[:8]
            for idx, row in enumerate(reader, start=1):
                if fname == "hsk30.csv":
                    simp = (row.get("Simplified") or "").strip()
                    if not simp:
                        continue
                    band_label, hsk_band = _parse_band(row.get("Level") or "")
                    code = (row.get("ID") or f"W-{idx}").strip()[:64]
                    imported_kinds.add("word")
                    pending.append(
                        HskSyllabusItem(
                            tenant=tenant,
                            syllabus_version=version,
                            item_kind="word",
                            band_label=band_label,
                            hsk_band=hsk_band,
                            code=code,
                            simplified=simp[:128],
                            traditional=(row.get("Traditional") or "").strip()[:128],
                            pinyin=(row.get("Pinyin") or "").strip()[:128],
                            pos=(row.get("POS") or "").strip()[:64],
                            source_repo=source_repo,
                            source_license="MIT",
                        )
                    )
                elif fname == "hsk30-chars.csv":
                    hanzi = (row.get("Hanzi") or "").strip()
                    if not hanzi:
                        continue
                    band_label, hsk_band = _parse_band(row.get("Level") or "")
                    imported_kinds.add("char")
                    pending.append(
                        HskSyllabusItem(
                            tenant=tenant,
                            syllabus_version=version,
                            item_kind="char",
                            band_label=band_label,
                            hsk_band=hsk_band,
                            code=f"C-{band_label}-{idx}-{sha_short}"[:64],
                            simplified=hanzi[:128],
                            traditional=(row.get("Traditional") or "").strip()[:128],
                            source_repo=source_repo,
                            source_license="MIT",
                        )
                    )
                elif fname == "hsk30-grammar.csv":
                    content = (row.get("Content") or "").strip()
                    details = (row.get("Details") or "").strip()
                    no_val = (row.get("No") or str(idx)).strip()
                    if not content and not details and not no_val:
                        continue
                    band_label, hsk_band = _parse_band(row.get("Level") or "")
                    imported_kinds.add("grammar")
                    pending.append(
                        HskSyllabusItem(
                            tenant=tenant,
                            syllabus_version=version,
                            item_kind="grammar",
                            band_label=band_label,
                            hsk_band=hsk_band,
                            code=f"G-{band_label}-{no_val}"[:64],
                            # Fall back Details -> Content -> Category so every grammar taxonomy row has a non-empty label
                            simplified=(details or content or (row.get("Category") or "").strip())[:128],
                            grammar_group=(row.get("Group") or "").strip()[:120],
                            grammar_category=(row.get("Category") or "").strip()[:120],
                            source_repo=source_repo,
                            source_license="MIT",
                        )
                    )

        if not pending:
            raise CommandError("No valid HSK syllabus records found in source directory.")

        counts = {"word": 0, "char": 0, "grammar": 0}
        for item in pending:
            counts[item.item_kind] += 1

        if dry_run:
            self.stdout.write(f"[dry-run] Would import {len(pending)} items: {counts}")
            return

        # Delete ONLY the item_kinds actually present in this import so single-file re-imports never wipe other kinds
        with transaction.atomic():
            HskSyllabusItem.objects.filter(
                tenant=tenant,
                syllabus_version=version,
                source_repo=source_repo,
                item_kind__in=imported_kinds,
            ).delete()
            HskSyllabusItem.objects.bulk_create(pending, batch_size=1000)

        self.stdout.write(
            self.style.SUCCESS(
                f"Imported {len(pending)} clean MIT syllabus items ({counts}) for version={version}."
            )
        )

    def _import_complete_json(self, tenant, jpath: Path, version: str, dry_run: bool) -> None:
        if "complete.min.json" in jpath.name.lower():
            raise CommandError("Refusing minified complete.min.json; use uncompressed complete.json only.")
        if not jpath.is_file():
            raise CommandError(f"File not found: {jpath}")
        raw_text = jpath.read_text(encoding="utf-8")
        _assert_no_forbidden_text(raw_text, jpath.name)
        data = json.loads(raw_text)
        if not isinstance(data, list):
            raise CommandError("complete.json must be a JSON array.")

        pending: list[HskSyllabusItem] = []
        for idx, entry in enumerate(data, start=1):
            if not isinstance(entry, dict):
                raise CommandError(f"Entry {idx} is not an object.")
            _assert_no_forbidden_keys(entry.keys(), jpath.name)
            extra_top = set(entry.keys()) - ALLOWED_COMPLETE_JSON_TOP
            if extra_top:
                raise CommandError(f"Non-whitelisted top-level keys {sorted(extra_top)} in {jpath.name}.")

            forms = entry.get("forms")
            if forms is None:
                forms = []
            if not isinstance(forms, list):
                raise CommandError(f"Entry {idx} 'forms' must be a list.")
            for fidx, f in enumerate(forms):
                if not isinstance(f, dict):
                    raise CommandError(f"Entry {idx} forms[{fidx}] must be an object.")
                _assert_no_forbidden_keys(f.keys(), jpath.name)
                extra_form = set(f.keys()) - ALLOWED_COMPLETE_JSON_FORM
                if extra_form:
                    raise CommandError(f"Non-whitelisted forms keys {sorted(extra_form)} in {jpath.name}.")
                trans = f.get("transcriptions")
                if trans is not None:
                    if not isinstance(trans, dict):
                        raise CommandError(f"Entry {idx} forms[{fidx}].transcriptions must be an object.")
                    _assert_no_forbidden_keys(trans.keys(), jpath.name)
                    extra_trans = set(trans.keys()) - ALLOWED_COMPLETE_JSON_TRANS
                    if extra_trans:
                        raise CommandError(
                            f"Non-whitelisted transcriptions keys {sorted(extra_trans)} in {jpath.name}."
                        )

            raw_levels = entry.get("level")
            if not isinstance(raw_levels, list):
                raise CommandError(f"Entry {idx} 'level' must be a list.")
            levels = [lv for lv in raw_levels if isinstance(lv, str) and lv.startswith("new-")]
            if not levels:
                continue
            raw_lv = levels[0].replace("new-", "")
            band_label, hsk_band = _parse_band(raw_lv)
            simp = str(entry.get("simplified") or "").strip()
            if not simp:
                continue

            raw_pos = entry.get("pos") or []
            if not isinstance(raw_pos, list):
                raise CommandError(f"Entry {idx} 'pos' must be a list.")
            first_form = forms[0] if forms else {}
            trad = str(first_form.get("traditional") or "")
            trans = first_form.get("transcriptions") or {}
            py = str(trans.get("pinyin") or "")
            pos = "/".join(str(p) for p in raw_pos)[:64]
            pending.append(
                HskSyllabusItem(
                    tenant=tenant,
                    syllabus_version=version,
                    item_kind="word",
                    band_label=band_label,
                    hsk_band=hsk_band,
                    code=f"DK-{band_label}-{idx}"[:64],
                    simplified=simp[:128],
                    traditional=trad[:128],
                    pinyin=py[:128],
                    pos=pos,
                    source_repo="drkameleon/complete-hsk-vocabulary",
                    source_license="MIT",
                )
            )

        if not pending:
            raise CommandError("No valid HSK 3.0 ('new-*') items found in complete.json; aborting without deleting existing records.")

        if dry_run:
            self.stdout.write(f"[dry-run] Would import {len(pending)} clean items from {jpath.name}.")
            return
        with transaction.atomic():
            HskSyllabusItem.objects.filter(
                tenant=tenant,
                syllabus_version=version,
                source_repo="drkameleon/complete-hsk-vocabulary",
                item_kind="word",
            ).delete()
            HskSyllabusItem.objects.bulk_create(pending, batch_size=1000)
        self.stdout.write(self.style.SUCCESS(f"Imported {len(pending)} items from {jpath.name}."))
