"""Tests for intelligent language detection with Linguist and fallback heuristics."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.language_detector import (
    DetectionReport,
    LanguageInfo,
    _detect_with_fallback,
    _detect_with_linguist,
    detect_repository_languages,
)


class TestLanguageDetector(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_single_language_python_repository(self):
        src = self.root / "src"
        src.mkdir()
        (src / "app.py").write_text("def main(): pass\n", encoding="utf-8")
        (src / "utils.py").write_text("def helper(): pass\n", encoding="utf-8")
        (self.root / "requirements.txt").write_text("requests==2.28.0\n", encoding="utf-8")

        report = detect_repository_languages(self.root)

        self.assertIn("python", report.languages)
        self.assertEqual(report.primary_language, "python")
        self.assertEqual(report.languages["python"].file_count, 2)
        self.assertEqual(report.languages["python"].detection_method, "extension_fallback")
        self.assertIn("src/app.py", report.languages["python"].files)
        self.assertIn("src/utils.py", report.languages["python"].files)
        self.assertGreaterEqual(report.languages["python"].confidence, 0.9)
        self.assertIn("requirements.txt", report.languages["python"].supporting_evidence.get("project_markers", []))

    def test_mixed_language_repository(self):
        (self.root / "backend").mkdir()
        (self.root / "frontend").mkdir()
        (self.root / "java_service").mkdir()

        (self.root / "backend" / "server.py").write_text("pass\n", encoding="utf-8")
        (self.root / "frontend" / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")
        (self.root / "frontend" / "app.js").write_text("console.log(1);\n", encoding="utf-8")
        (self.root / "java_service" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
        (self.root / "pom.xml").write_text("<project></project>\n", encoding="utf-8")

        report = detect_repository_languages(self.root)

        self.assertEqual(set(report.languages.keys()), {"python", "typescript", "javascript", "java"})
        self.assertEqual(report.languages["python"].file_count, 1)
        self.assertEqual(report.languages["typescript"].file_count, 1)
        self.assertEqual(report.languages["javascript"].file_count, 1)
        self.assertEqual(report.languages["java"].file_count, 1)
        self.assertIn("pom.xml", report.languages["java"].supporting_evidence.get("project_markers", []))

    def test_fallback_detection_when_linguist_unavailable(self):
        (self.root / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")
        (self.root / "go.mod").write_text("module example\n", encoding="utf-8")

        with patch("shutil.which", return_value=None):
            report = detect_repository_languages(self.root)

        self.assertEqual(report.detection_method, "extension_fallback")
        self.assertIn("go", report.languages)
        self.assertEqual(report.languages["go"].file_count, 1)

    def test_linguist_success_parsed_properly(self):
        (self.root / "app.py").write_text("pass\n", encoding="utf-8")
        fake_linguist_output = '{"Python": ["app.py"]}'

        with patch("shutil.which", return_value="/usr/bin/linguist"), patch(
            "subprocess.run"
        ) as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = fake_linguist_output
            report = detect_repository_languages(self.root)

        self.assertEqual(report.detection_method, "github-linguist")
        self.assertIn("python", report.languages)
        self.assertEqual(report.languages["python"].files, ["app.py"])

    def test_legacy_language_cobol_detection_by_extension_and_content(self):
        legacy = self.root / "cobol"
        legacy.mkdir()
        (legacy / "ACCOUNT.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. ACCOUNT.\n"
            "       PROCEDURE DIVISION.\n"
            "           DISPLAY 'HELLO'.\n",
            encoding="utf-8",
        )
        (legacy / "COPYBOOK.cpy").write_text("       01 RECORD-DATA PIC X(10).\n", encoding="utf-8")

        report = detect_repository_languages(self.root)

        self.assertIn("cobol", report.languages)
        self.assertEqual(report.languages["cobol"].file_count, 2)
        self.assertIn("cobol/ACCOUNT.cbl", report.languages["cobol"].files)
        self.assertIn("cobol/COPYBOOK.cpy", report.languages["cobol"].files)
        self.assertGreaterEqual(report.languages["cobol"].confidence, 0.85)

    def test_legacy_language_jcl_detection_by_extension_and_heuristics(self):
        (self.root / "DAILYJOB.jcl").write_text(
            "//DAILYJOB JOB (ACCT),'DAILY RUN',CLASS=A\n"
            "//STEP01   EXEC PGM=ACCOUNT\n"
            "//SYSIN    DD *\n",
            encoding="utf-8",
        )
        (self.root / "NIGHTLY.txt").write_text(
            "//NIGHTJOB JOB (ACCT),'NIGHT RUN',CLASS=B\n"
            "//STEP01   EXEC PGM=BACKUP\n",
            encoding="utf-8",
        )

        report = detect_repository_languages(self.root)

        self.assertIn("jcl", report.languages)
        self.assertEqual(report.languages["jcl"].file_count, 2)
        self.assertIn("DAILYJOB.jcl", report.languages["jcl"].files)
        self.assertIn("NIGHTLY.txt", report.languages["jcl"].files)

    def test_detects_additional_legacy_language_extensions(self):
        examples = {
            "pl1": "program.pli",
            "hlasm": "module.hlasm",
            "rexx": "script.rexx",
            "rpg": "program.rpgle",
            "natural": "module.nsp",
            "easytrieve": "report.ezt",
            "fortran": "program.f90",
            "vb6": "form.frm",
        }
        for filename in examples.values():
            (self.root / filename).write_text("", encoding="utf-8")

        report = _detect_with_fallback(self.root)

        for language, filename in examples.items():
            with self.subTest(language=language):
                self.assertEqual(report.languages[language].files, [filename])

    def test_ignores_vendored_binary_and_cache_directories(self):
        (self.root / "node_modules" / "pkg").mkdir(parents=True)
        (self.root / "node_modules" / "pkg" / "lib.js").write_text("ignored\n", encoding="utf-8")
        (self.root / ".venv" / "lib").mkdir(parents=True)
        (self.root / ".venv" / "lib" / "pip.py").write_text("ignored\n", encoding="utf-8")
        (self.root / "build").mkdir()
        (self.root / "build" / "app.exe").write_bytes(b"\x00\x01\x02")
        (self.root / "main.py").write_text("pass\n", encoding="utf-8")
        (self.root / "bundle.min.js").write_text("minified\n", encoding="utf-8")

        report = detect_repository_languages(self.root)

        self.assertEqual(list(report.languages.keys()), ["python"])
        self.assertEqual(report.languages["python"].file_count, 1)
        self.assertGreater(report.ignored_files_count, 0)

    def test_unknown_and_unclassified_files_are_not_guessed(self):
        (self.root / "custom.unknown_xyz").write_text("some proprietary format\n", encoding="utf-8")
        (self.root / "plain_notes.data").write_text("some random data\n", encoding="utf-8")
        (self.root / "valid.py").write_text("pass\n", encoding="utf-8")

        report = detect_repository_languages(self.root)

        self.assertIn("python", report.languages)
        self.assertEqual(report.languages["python"].file_count, 1)
        self.assertIn("custom.unknown_xyz", report.unknown_files)
        self.assertIn("plain_notes.data", report.unknown_files)
        self.assertEqual(len(report.unknown_files), 2)


if __name__ == "__main__":
    unittest.main()
