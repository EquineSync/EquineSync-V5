"""Mutation-style checks of repository discovery and display-name enforcement.

Each fixture is a new, previously unknown source path. No app/database imports.
Run from repository root: python3 -m unittest discover -s scripts/tests -p test_brand_spelling.py
"""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_brand_spelling import scan

REPO = Path(__file__).resolve().parents[2]


class BrandGuardMutationTests(unittest.TestCase):
    def check_fixture(self, files, expected_bad=(), *, parse_failure=False):
        with tempfile.TemporaryDirectory(prefix="equinesync-brand-guard-") as temporary:
            root = Path(temporary)
            for name, content in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            findings, count = scan(root, REPO)
            messages = "\n".join(f"{f.file}: {f.message}" for f in findings)
            if expected_bad:
                for name in expected_bad:
                    self.assertTrue(any(f.file == name and ("parse failed" in f.message if parse_failure else "use EquineSync" in f.message) for f in findings), messages or f"Missed {name}")
                if not parse_failure: self.assertFalse(any("parse failed" in f.message for f in findings), messages)
            else:
                self.assertEqual(findings, [], messages)
            return findings, count

    def test_new_nested_frontend_source_is_discovered_in_all_supported_languages(self):
        files = {
            "frontend/src/features/brand/new/deep/Unseen.jsx": "export const X = () => <h1>Equine-Sync</h1>;",
            "frontend/src/pages/admin/new/Unseen.tsx": "export const X = (): any => <h1>Equinesync</h1>;",
            "frontend/src/features/newCopy.ts": 'export const heading: string = "EQUINESYNC";',
            "frontend/src/features/newCopy.js": 'export const heading = `Equine Sync`;',
        }
        self.check_fixture(files, files)

    def test_unicode_separators_and_ascii_dot_are_not_a_workaround(self):
        files = {f"frontend/src/new/Brand{i}.jsx": f'export const X = () => <h1>{brand}</h1>;'
                 for i, brand in enumerate(["Equine\u2011Sync", "Equine\u200bSync", "Equine\u00a0Sync", "Equine.Sync", "equinesync", "EQUINE_SYNC"])}
        self.check_fixture(files, files)

    def test_split_wordmarks_and_js_concatenation_are_checked(self):
        files = {
            "frontend/src/new/Split.jsx": 'export const X = () => <div><span>Equine-</span><span>Sync</span></div>;',
            "frontend/src/new/Space.jsx": 'export const X = () => <div><span>Equine</span>{" "}<span>Sync</span></div>;',
            "frontend/src/new/Concat.js": 'export const heading = "Equine" + "-" + "Sync";',
        }
        self.check_fixture(files, files)

    def test_accessible_and_tooltip_copy_cannot_use_machine_exceptions(self):
        files = {
            "frontend/src/new/Image.jsx": 'export const X = () => <img src="/Equine Sync Legacy.jpeg" alt="Equine Sync Legacy.jpeg"/>;',
            "frontend/src/new/Tooltip.jsx": 'export const X = () => <button title={"equinesync-api"}>Open</button>;',
            "frontend/src/new/Accessible.jsx": 'export const X = () => <button aria-label="Equine-Sync home">Open</button>;',
        }
        self.check_fixture(files, files)

    def test_colon_namespaced_machine_keys_pass_but_copy_after_a_colon_does_not(self):
        allowed = {
            "backend/core/new/keys.py": 'def key(action, operation_id):\n    return f"equinesync:{action}:{operation_id}"\n\nKEY = "equinesync:horseops:draft:v2"\n',
        }
        self.check_fixture(allowed)
        rejected = {
            "backend/core/new/copy_after_colon.py": 'heading = "equinesync: your barn"\n',
            "backend/core/new/wrong_case_key.py": 'KEY = "Equinesync:report:v1"\n',
            # a key-like prefix inside copy is copy (static and interpolated, Python and JavaScript)
            "backend/copy/new_heading.py": 'heading = "equinesync:your barn is ready"\n',
            "backend/copy/new_dynamic.py": 'def subject(name):\n    return f"equinesync:{name} is ready"\n',
            "frontend/src/pages/NewHeading.jsx": 'const heading = "equinesync:your barn is ready"; export const X = () => <h1>{heading}</h1>;',
            "frontend/src/pages/NewDynamic.jsx": 'export const X = ({name}) => { const heading = `equinesync:${name} is ready`; return <h1>{heading}</h1>; };',
            "backend/copy/single_segment.py": 'label = "equinesync:report"\n',
        }
        self.check_fixture(rejected, rejected)

    def test_new_email_and_export_surfaces_are_discovered(self):
        files = {
            "backend/email_templates/new/receipt.html": '<h1><span>Equine-</span><span>Sync</span></h1>',
            "backend/core/new/exporter.py": 'def export():\n    return f"EQUINESYNC report for {123}"\n',
            "backend/routes/new/store.py": 'product = {"name": "Equine Sync Training"}\n',
            "backend/new/svg_export.py": 'card = \'<svg><text>Equine-Sync</text></svg>\'\n',
        }
        self.check_fixture(files, files)

    def test_email_attribute_and_html_entity_mutations_fail(self):
        files = {
            "backend/email_templates/new/image.html": '<img alt="Equine&#x2011;Sync" src="https://equine-sync.com/logo.png">',
            "frontend/public/new/index.html": '<title>Equine&#32;Sync</title><p>EquineSync</p>',
        }
        self.check_fixture(files, files)

    def test_embedded_html_and_python_string_concatenation(self):
        files = {
            "frontend/src/new/email.js": 'export const copy = "<span>Equine-</span><span>Sync</span>";',
            "backend/new/email.py": 'body = "Equine" + "-" + "Sync"\n',
        }
        self.check_fixture(files, files)

    def test_blocks_literal_interpolation_and_non_database_fallbacks_cannot_hide_brand(self):
        files = {
            "frontend/src/new/Template.js": "export const text = `Equine-${'Sync'}`;",
            "backend/new/template.py": 'body = f"Equine-{\'Sync\'}"\n',
            "backend/new/non_database_set.py": 'titles = {"equinesync"}\n',
            "backend/new/filename_copy.py": 'title = "EQUINESYNC welcome.csv"\n',
            "backend/new/fallback.py": 'title = supplied_title or "equinesync"\n',
            "frontend/public/new/blocks.html": '<p>Join</p><p>Equine-Sync</p><p>today</p>',
            "frontend/src/new/Blocks.jsx": 'export const X = () => <div><p>Join</p><p>Equine-Sync</p><p>today</p></div>;',
            "frontend/public/new/wordmark.svg": '<svg><text>Equine-Sync</text></svg>',
        }
        self.check_fixture(files, files)

    def test_public_and_native_display_metadata_are_enforced(self):
        files = {
            "frontend/public/manifest.json": '{"name":"Equine-Sync","short_name":"EquineSync"}',
            "frontend/public/new/index.html": '<meta name="application-name" content="Equinesync">',
            "frontend/capacitor.config.json": '{"appName":"EQUINESYNC","appId":"com.equinesync.app"}',
            "frontend/android/app/src/main/res/values-es/strings.xml": '<resources><string name="app_name">Equine Sync</string></resources>',
            "frontend/ios/App/App/Info.plist": '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleDisplayName</key><string>Equine-Sync</string></dict></plist>',
        }
        self.check_fixture(files, files)

    def test_urls_do_not_hide_neighboring_incorrect_copy(self):
        files = {
            "frontend/src/new/address.jsx": 'export const X = () => <p>Equine-Sync https://equine-sync.com support@equine-sync.com</p>;',
            "backend/new/address.py": 'body = "Visit https://equine-sync.com for Equine Sync"\n',
        }
        self.check_fixture(files, files)

    def test_canonical_copy_addresses_machine_ids_and_historical_resource_names_pass(self):
        files = {
            "frontend/src/new/Valid.jsx": '''import oldAsset from "../assets/Equine Sync Legacy.jpeg";
// Historical Equine-Sync spelling in a source comment is not displayed copy.
export const X = () => <div className="bg-equinesync-graphite"><span>Equine</span>
<span>Sync</span><img src={oldAsset} alt="EquineSync"/><a href="https://www.equine-sync.com">https://www.equine-sync.com</a><p>Contact support@equine-sync.com</p></div>;
const id = "equinesync.push.device_id";
const service = "equinesync-web";
const inputClass = "placeholder-equinesync-frost/30 bg-equinesync-darkLift text-equinesync-onDark";
const download = "equinesync-report.csv";''',
            "backend/new/valid.py": '''"""Historical Equine Sync module description."""
# Equine-Sync is a comment.
name = "EquineSync"
body = "EquineSync <support@equine-sync.com> https://equine-sync.com"
metadata = {"equinesync_invoice_id": "test"}
logger_name = "equinesync.invoice"
ALLOWED_API_HOSTS = {"equinesync-api-app-development.onrender.com"}
REFUSED_DB_NAMES = {"equinesync_production", "equinesync", "equinesync_app"}
product_id = "com.equinesync.app.basic"
filename = "equinesync-report.csv"
''',
            "frontend/public/new/index.html": '<!-- Equine-Sync historical comment --><h1>EquineSync</h1><a href="https://equine-sync.com">equine-sync.com</a>',
            "frontend/capacitor.config.json": '{"appName":"EquineSync","appId":"com.equinesync.app","server":{"hostname":"www.equine-sync.com"}}',
        }
        self.check_fixture(files)

    def test_source_parse_errors_fail_closed(self):
        files = {"frontend/src/new/Broken.jsx": 'export const Broken = () => <h1>',
                 "backend/new/broken.py": 'def broken(:\n'}
        findings, _ = self.check_fixture(files, files, parse_failure=True)
        self.assertTrue(all("parse failed" in item.message for item in findings))

    def test_fixture_and_comment_only_sources_do_not_create_false_positives(self):
        self.check_fixture({"frontend/src/new/Allowed.test.jsx": 'const bad = "Equine-Sync";',
                            "backend/tests/test_example.py": 'bad = "Equine-Sync"',
                            "backend/new/comment.py": '# Equine-Sync\n"""Equine Sync"""\n'})


if __name__ == "__main__": unittest.main()
