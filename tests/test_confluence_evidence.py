import tempfile
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from confluence_evidence import (
    ConfluenceClient,
    ConfluenceError,
    check_tc_sync_status,
    collect_evidence,
    find_page_test_cases,
    parse_selection,
    render_evidence,
    render_tc_evidence,
    update_table_rows,
    update_table_rows_by_tc,
)


class EvidenceTests(unittest.TestCase):
    def test_selection_supports_ranges_and_all(self):
        available = ["TC001", "TC002", "TC003", "TC004", "TC005"]
        self.assertEqual(parse_selection("TC001,TC003-TC005", available), ["TC001", "TC003", "TC004", "TC005"])
        self.assertEqual(parse_selection("all", available), available)
        with self.assertRaises(ValueError):
            parse_selection("", available)

    def test_empty_folder_is_skipped_and_root_log_is_mapped(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Database").mkdir(parents=True)
            (tc / "Empty").mkdir()
            (tc / "log.txt").write_text("log", encoding="utf-8")
            (tc / "Database" / "db.txt").write_text("db", encoding="utf-8")
            items = collect_evidence(tc)
            self.assertEqual([(item.category, item.path.name) for item in items], [("Database", "db.txt"), ("Log", "log.txt")])

    def test_root_log_and_kafka_are_rendered_as_inline_text(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            tc.mkdir()
            (tc / "log.txt").write_text("line 1\nline <2>", encoding="utf-8")
            (tc / "kafka.txt").write_text("consumer offset: 42", encoding="utf-8")
            rendered = render_evidence(["TC001"], Path(temp), "123")

        self.assertIn("<p>line 1<br />line &lt;2&gt;</p>", rendered[10])
        self.assertIn("<p>consumer offset: 42</p>", rendered[10])
        self.assertNotIn("/download/attachments/123/log.txt", rendered[10])
        self.assertNotIn("log.txt", rendered[10])
        self.assertNotIn("TC001", rendered[10])

    def test_subfolder_log_and_kafka_are_also_rendered_as_inline_text(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Log").mkdir(parents=True)
            (tc / "Kafka").mkdir(parents=True)
            (tc / "Log" / "log.txt").write_text("level=debug msg=test", encoding="utf-8")
            (tc / "Kafka" / "kafka.txt").write_text('{"topic":"nds"}', encoding="utf-8")
            items = collect_evidence(tc)
            rendered = render_evidence(["TC001"], Path(temp), "123")

        self.assertTrue(all(item.inline_text for item in items))
        self.assertIn("<p>level=debug msg=test</p>", rendered[10])
        self.assertIn("<p>{&quot;topic&quot;:&quot;nds&quot;}</p>", rendered[10])
        self.assertNotIn("/download/attachments/", rendered[10])
        self.assertNotIn("log.txt", rendered[10])
        self.assertNotIn("kafka.txt", rendered[10])

    def test_expand_titles_use_folder_names_and_merge_selected_cases(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in ("TC001", "TC002"):
                tc = Path(temp) / name
                (tc / "Database").mkdir(parents=True)
                (tc / "Database" / "1. db.png").write_bytes(b"png")
            rendered = render_evidence(["TC001", "TC002"], Path(temp), "123")

        self.assertEqual(rendered[10].count('ac:name="title">Database</ac:parameter>'), 1)
        self.assertNotIn("TC001", rendered[10])
        self.assertNotIn("TC002", rendered[10])

    def test_attachment_order_is_numeric_without_tc_labels(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Screen Capture").mkdir(parents=True)
            for name in ("10. tenth.png", "2. second.png", "1. first.png"):
                (tc / "Screen Capture" / name).write_bytes(b"png")
            rendered = render_evidence(["TC001"], Path(temp), "123")

        first = rendered[9].find("1. first.png")
        second = rendered[9].find("2. second.png")
        tenth = rendered[9].find("10. tenth.png")
        self.assertLess(first, second)
        self.assertLess(second, tenth)
        self.assertNotIn(">TC001</strong>", rendered[9])

    def test_custom_folders_placed_in_row_9(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "CORE").mkdir(parents=True)
            (tc / "PIS").mkdir(parents=True)
            (tc / "NDS").mkdir(parents=True)
            (tc / "Database").mkdir(parents=True)
            (tc / "CORE" / "core.png").write_bytes(b"png")
            (tc / "PIS" / "pis.png").write_bytes(b"png")
            (tc / "NDS" / "nds.png").write_bytes(b"png")
            (tc / "Database" / "db.png").write_bytes(b"png")

            rendered = render_tc_evidence("TC001", Path(temp), "123")

        # Row 9 must contain custom folders (CORE, PIS, NDS)
        self.assertIn('ac:name="title">CORE</ac:parameter>', rendered[9])
        self.assertIn('ac:name="title">PIS</ac:parameter>', rendered[9])
        self.assertIn('ac:name="title">NDS</ac:parameter>', rendered[9])
        self.assertNotIn('ac:name="title">Database</ac:parameter>', rendered[9])

        # Row 10 must contain Database
        self.assertIn('ac:name="title">Database</ac:parameter>', rendered[10])
        self.assertNotIn('ac:name="title">CORE</ac:parameter>', rendered[10])

    def test_row_rendering_replaces_only_last_cell(self):
        storage = "".join(f"<table><tr><td>row {i}</td><td>old</td></tr></table>" for i in range(1, 11))
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Screen Capture").mkdir(parents=True)
            (tc / "Screen Capture" / "capture.png").write_bytes(b"png")
            rendered = render_evidence(["TC001"], Path(temp), "123")
        updated = update_table_rows(storage, {9: rendered[9], 10: rendered[10]})
        self.assertIn("row 8</td><td>old", updated)
        self.assertIn("row 9</td><td>old<ac:structured-macro", updated)
        self.assertIn("row 10</td><td>old", updated)

    def test_expand_reconciliation_preserves_matching_and_removes_stale(self):
        existing = (
            '<table><tr><td>row 1</td><td>old</td></tr></table>'
            * 8
            + '<table><tr><td>row 9</td><td>'
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Log</ac:parameter>'
            '<ac:rich-text-body>existing log</ac:rich-text-body></ac:structured-macro>'
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Stale</ac:parameter>'
            '<ac:rich-text-body>remove me</ac:rich-text-body></ac:structured-macro>'
            '</td></tr></table>'
            '<table><tr><td>row 10</td><td></td></tr></table>'
        )
        desired = (
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Log</ac:parameter>'
            '<ac:rich-text-body>new log</ac:rich-text-body></ac:structured-macro>'
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Kafka</ac:parameter>'
            '<ac:rich-text-body>new kafka</ac:rich-text-body></ac:structured-macro>'
        )
        updated = update_table_rows(existing, {9: desired, 10: ""})
        self.assertNotIn("existing log", updated)
        self.assertIn("new log", updated)
        self.assertNotIn("remove me", updated)
        self.assertIn(">Kafka</ac:parameter>", updated)

    def test_reconcile_replaces_old_log_attachment_link_and_empty_expand(self):
        existing = (
            "<table><tr><td>row 1</td><td>old</td></tr></table>" * 9
            + "<table><tr><td>Log &amp; Database</td><td>"
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Database</ac:parameter>'
            "<ac:rich-text-body><p><br /></p></ac:rich-text-body></ac:structured-macro>"
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Kafka</ac:parameter>'
            "<ac:rich-text-body/></ac:structured-macro>"
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Log</ac:parameter>'
            '<ac:rich-text-body><p><a href="/download/attachments/123/log.txt">log.txt</a></p></ac:rich-text-body></ac:structured-macro>'
            "</td></tr></table>"
        )
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Database").mkdir(parents=True)
            (tc / "Log").mkdir(parents=True)
            (tc / "Database" / "1. db.png").write_bytes(b"png")
            (tc / "Log" / "log.txt").write_text("level=debug msg=ok", encoding="utf-8")
            rendered = render_evidence(["TC001"], Path(temp), "123")
        updated = update_table_rows(existing, rendered)
        self.assertNotIn("log.txt", updated)
        self.assertIn("<p>level=debug msg=ok</p>", updated)
        self.assertIn('ri:filename="1. db.png"', updated)

    def test_multi_tc_page_updates_only_selected_tc_tables(self):
        def make_tc_table(tc_name: str, existing_db: str = "") -> str:
            rows = [f"<tr><td>No. Test Case</td><td>{tc_name}</td></tr>"]
            rows.extend(f"<tr><td>Field {i}</td><td>val</td></tr>" for i in range(2, 9))
            rows.append("<tr><td>Screen Capture</td><td></td></tr>")
            rows.append(f"<tr><td>Log &amp; Database</td><td>{existing_db}</td></tr>")
            return "<table>" + "".join(rows) + "</table>"

        tc1_db = (
            '<ac:structured-macro ac:name="expand"><ac:parameter ac:name="title">Database</ac:parameter>'
            '<ac:rich-text-body><p><ac:image><ri:attachment ri:filename="1. db.png" /></ac:image></p></ac:rich-text-body></ac:structured-macro>'
        )
        storage = make_tc_table("TC001", tc1_db) + make_tc_table("TC002") + make_tc_table("TC003")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for tc_name in ("TC002", "TC003"):
                tc = root / tc_name
                (tc / "Database").mkdir(parents=True)
                (tc / "Log").mkdir(parents=True)
                (tc / "Screen Capture").mkdir(parents=True)
                (tc / "Database" / "1. db.png").write_bytes(b"png")
                (tc / "Log" / "log.txt").write_text(f"log for {tc_name}", encoding="utf-8")
                (tc / "Screen Capture" / "1. core.png").write_bytes(b"png")

            rendered_by_tc = {tc: render_tc_evidence(tc, root, "123") for tc in ("TC002", "TC003")}

        updated = update_table_rows_by_tc(storage, rendered_by_tc)
        self.assertIn('ri:filename="1. db.png"', updated)
        self.assertIn('ri:filename="TC002_Database_1. db.png"', updated)
        self.assertIn('ri:filename="TC003_Database_1. db.png"', updated)
        self.assertIn("log for TC002", updated)
        self.assertIn("log for TC003", updated)
        tc1_end = updated.index("TC002")
        self.assertNotIn("log for TC002", updated[:tc1_end])
        self.assertNotIn("TC002_Database", updated[:tc1_end])
        self.assertEqual(find_page_test_cases(storage), ["TC001", "TC002", "TC003"])
        with self.assertRaises(ValueError):
            update_table_rows_by_tc(storage, {"TC099": rendered_by_tc["TC002"]})

    def test_images_are_rendered_horizontally_within_same_paragraph(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC001"
            (tc / "Screen Capture").mkdir(parents=True)
            (tc / "Screen Capture" / "1. core.png").write_bytes(b"png")
            (tc / "Screen Capture" / "2. inquiry.png").write_bytes(b"png")
            rendered = render_tc_evidence("TC001", Path(temp), "123")

        markup = rendered[9]
        self.assertEqual(markup.count("<p>"), 1)
        self.assertIn(
            'ri:filename="TC001_Screen Capture_1. core.png" /></ac:image> <ac:image',
            markup,
        )

    def test_sync_status_skips_when_matching_and_updates_when_local_changes(self):
        rows = ["<tr><td>No. Test Case</td><td>TC002</td></tr>"]
        rows.extend(f"<tr><td>Field {i}</td><td>val</td></tr>" for i in range(2, 9))
        rows.append("<tr><td>Screen Capture</td><td></td></tr>")
        rows.append("<tr><td>Log &amp; Database</td><td></td></tr>")
        storage = "<table>" + "".join(rows) + "</table>"

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tc = root / "TC002"
            (tc / "Database").mkdir(parents=True)
            (tc / "Log").mkdir(parents=True)
            (tc / "Screen Capture").mkdir(parents=True)
            (tc / "Database" / "1. db.png").write_bytes(b"png")
            (tc / "Log" / "log.txt").write_text("log v1", encoding="utf-8")
            (tc / "Screen Capture" / "1. core.png").write_bytes(b"png")

            rendered_v1 = render_tc_evidence("TC002", root, "123")
            is_synced, mismatches = check_tc_sync_status(storage, rendered_v1, tc_name="TC002")
            self.assertFalse(is_synced)
            self.assertEqual(len(mismatches), 3)

            synced_storage = update_table_rows(storage, rendered_v1, tc_name="TC002")
            is_synced_after, mismatches_after = check_tc_sync_status(synced_storage, rendered_v1, tc_name="TC002")
            self.assertTrue(is_synced_after)
            self.assertEqual(mismatches_after, [])

            # Add a second file in local Screen Capture -> should detect mismatch and update
            (tc / "Screen Capture" / "2. inquiry.png").write_bytes(b"png")
            rendered_v2 = render_tc_evidence("TC002", root, "123")
            is_synced_v2, mismatches_v2 = check_tc_sync_status(synced_storage, rendered_v2, tc_name="TC002")
            self.assertFalse(is_synced_v2)
            self.assertEqual(mismatches_v2, ["Screen Capture (isi belum sesuai)"])

            updated_v2 = update_table_rows(synced_storage, rendered_v2, tc_name="TC002")
            self.assertIn('ri:filename="TC002_Screen Capture_2. inquiry.png"', updated_v2)
            self.assertIn('ac:height="400"', updated_v2)
            self.assertTrue(check_tc_sync_status(updated_v2, rendered_v2, tc_name="TC002")[0])

            # If Confluence has original-size image (without ac:height="400"), it should be detected and resized to large
            original_size_storage = updated_v2.replace('ac:height="400"', "")
            self.assertFalse(check_tc_sync_status(original_size_storage, rendered_v2, tc_name="TC002")[0])
            resized_storage = update_table_rows(original_size_storage, rendered_v2, tc_name="TC002")
            self.assertIn('ac:height="400"', resized_storage)
            self.assertTrue(check_tc_sync_status(resized_storage, rendered_v2, tc_name="TC002")[0])

    def test_duplicate_attachment_error_is_retried_as_update(self):
        client = ConfluenceClient("https://example.test", "token")
        calls = []

        def request(method, path, **kwargs):
            calls.append((method, path))
            if method == "POST" and path.endswith("/child/attachment"):
                raise ConfluenceError(
                    'POST failed (400): {"message":"Cannot add a new attachment with same file name as an existing attachment: x.png"}'
                )
            if method == "GET":
                return 200, b'{"results":[{"id":"attachment-1"}]}'
            return 200, b""

        client._request = request
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "x.png"
            path.write_bytes(b"png")
            from confluence_evidence import EvidenceFile

            client.upload_attachment("123", EvidenceFile("Database", path))
        self.assertEqual([method for method, _ in calls], ["POST", "GET", "POST"])

    @patch("urllib.request.urlopen")
    def test_request_retries_on_remote_disconnected(self, mock_urlopen):
        import http.client
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = b'{"ok": true}'
        mock_response.__enter__.return_value = mock_response

        mock_urlopen.side_effect = [
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            mock_response,
        ]

        client = ConfluenceClient("https://example.test", "token", retry_delay=0.01)
        status, data = client._request("GET", "/test")
        self.assertEqual(status, 200)
        self.assertEqual(data, b'{"ok": true}')
        self.assertEqual(mock_urlopen.call_count, 3)

    @patch("urllib.request.urlopen")
    def test_request_raises_after_max_retries(self, mock_urlopen):
        import http.client
        mock_urlopen.side_effect = http.client.RemoteDisconnected("Remote end closed connection without response")

        client = ConfluenceClient("https://example.test", "token", max_retries=2, retry_delay=0.01)
        with self.assertRaises(ConfluenceError) as ctx:
            client._request("GET", "/test")
        self.assertIn("Remote end closed connection without response", str(ctx.exception))
        self.assertEqual(mock_urlopen.call_count, 3)


    def test_reconcile_handles_nested_macros_without_corrupting_xhtml(self):
        from confluence_evidence import _reconcile_cell
        existing_cell = (
            '<td><p><ac:structured-macro ac:name="expand">'
            '<ac:parameter ac:name="title">Log</ac:parameter>'
            '<ac:rich-text-body><div>'
            '<ac:structured-macro ac:name="code"><ac:plain-text-body>old</ac:plain-text-body></ac:structured-macro>'
            '</div></ac:rich-text-body></ac:structured-macro></p></td>'
        )
        desired = (
            '<ac:structured-macro ac:name="expand">'
            '<ac:parameter ac:name="title">Log</ac:parameter>'
            '<ac:rich-text-body><p>new log</p></ac:rich-text-body></ac:structured-macro>'
        )
        reconciled, _ = _reconcile_cell(existing_cell, desired)
        self.assertNotIn("old", reconciled)
        self.assertNotIn("</div>", reconciled)
        self.assertIn("<p>new log</p>", reconciled)

    def test_txt_files_in_any_folder_are_inline_text_in_row_9(self):
        with tempfile.TemporaryDirectory() as temp:
            tc = Path(temp) / "TC096"
            (tc / "Test").mkdir(parents=True)
            (tc / "Test" / "test.txt").write_text("Hello inline test", encoding="utf-8")
            (tc / "Test" / "test.png").write_bytes(b"png")

            items = collect_evidence(tc)
            # test.txt should be inline text
            txt_item = next(it for it in items if it.path.name == "test.txt")
            self.assertTrue(txt_item.inline_text)

            # test.png should not be inline text
            png_item = next(it for it in items if it.path.name == "test.png")
            self.assertFalse(png_item.inline_text)

            rendered = render_tc_evidence("TC096", Path(temp), "123")

        # Row 9 must contain the expand for Test with inline text
        self.assertIn('ac:name="title">Test</ac:parameter>', rendered[9])
        self.assertIn("<p>Hello inline test</p>", rendered[9])
        self.assertIn('ri:filename="TC096_Test_test.png"', rendered[9])
        self.assertNotIn("/download/attachments/123/TC096_Test_test.txt", rendered[9])

    def test_parse_excel_column_row_spec_supports_flexible_formats(self):
        from confluence_evidence import parse_excel_column_row_spec

        self.assertEqual(parse_excel_column_row_spec("A2-A97"), ("A", 2, 97))
        self.assertEqual(parse_excel_column_row_spec("b2:b15"), ("B", 2, 15))
        self.assertEqual(parse_excel_column_row_spec("C 2-10"), ("C", 2, 10))
        self.assertEqual(parse_excel_column_row_spec("B2"), ("B", 2, 2))
        self.assertEqual(parse_excel_column_row_spec("D", 2, 50), ("D", 2, 50))

    def test_read_xlsx_and_extract_scenarios(self):
        import zipfile
        from confluence_evidence import (
            extract_scenarios_from_excel,
            list_excel_sheets,
            read_excel_sheet_cells,
        )

        with tempfile.TemporaryDirectory() as temp:
            xlsx_path = Path(temp) / "scenarios.xlsx"
            with zipfile.ZipFile(xlsx_path, "w") as zf:
                zf.writestr(
                    "xl/workbook.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    '<sheets><sheet name="NDS LN" sheetId="1" r:id="rId1"/></sheets></workbook>',
                )
                zf.writestr(
                    "xl/_rels/workbook.xml.rels",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                )
                zf.writestr(
                    "xl/sharedStrings.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    "<si><t>TC001</t></si>"
                    "<si><t>NDS Nomor LN</t></si>"
                    "<si><t>Inquiry nomor LN valid</t></si>"
                    "<si><t>User terdaftar</t></si>"
                    "<si><t>No HP +601234</t></si>"
                    "<si><t>1. Buka menu\n2. Input nomor</t></si>"
                    "<si><t>Berhasil inquiry</t></si>"
                    "<si><t>TC002</t></si>"
                    "<si><t>Inquiry nomor LN invalid</t></si>"
                    "</sst>",
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                    "<sheetData>"
                    '<row r="2">'
                    '<c r="A2" t="s"><v>0</v></c>'
                    '<c r="B2" t="s"><v>1</v></c>'
                    '<c r="C2" t="s"><v>2</v></c>'
                    '<c r="D2" t="s"><v>3</v></c>'
                    '<c r="E2" t="s"><v>4</v></c>'
                    '<c r="F2" t="s"><v>5</v></c>'
                    '<c r="G2" t="s"><v>6</v></c>'
                    "</row>"
                    '<row r="3">'
                    '<c r="A3" t="s"><v>7</v></c>'
                    '<c r="C3" t="s"><v>8</v></c>'
                    '<c r="D3" t="s"><v>3</v></c>'
                    '<c r="E3" t="s"><v>4</v></c>'
                    '<c r="F3" t="s"><v>5</v></c>'
                    '<c r="G3" t="s"><v>6</v></c>'
                    "</row>"
                    "</sheetData>"
                    '<mergeCells count="1"><mergeCell ref="B2:B3"/></mergeCells>'
                    "</worksheet>",
                )

            sheets = list_excel_sheets(xlsx_path)
            self.assertEqual(sheets, ["NDS LN"])

            cells, max_row = read_excel_sheet_cells(xlsx_path, "NDS LN")
            self.assertEqual(max_row, 3)
            # Merged cell B2:B3 should propagate to B3
            self.assertEqual(cells[("B", 3)], "NDS Nomor LN")

            specs = {
                "tc_number": "A2-A3",
                "function": "B2-B3",
                "scenario": "C2-C3",
                "pre_condition": "D",
                "input_data": "E",
                "steps": "F",
                "expected_result": "G",
            }
            scenarios = extract_scenarios_from_excel(cells, specs)
            self.assertEqual(len(scenarios), 2)
            self.assertEqual(scenarios[0].tc_name, "TC001")
            self.assertEqual(scenarios[0].function, "NDS Nomor LN")
            self.assertEqual(scenarios[0].scenario, "Inquiry nomor LN valid")
            self.assertEqual(scenarios[0].steps, "1. Buka menu\n2. Input nomor")
            self.assertEqual(scenarios[1].tc_name, "TC002")
            self.assertEqual(scenarios[1].function, "NDS Nomor LN")
            self.assertEqual(scenarios[1].scenario, "Inquiry nomor LN invalid")

    def test_update_tc_scenario_rows_updates_existing_and_appends_new(self):
        from confluence_evidence import (
            ScenarioData,
            check_tc_scenario_sync_status,
            update_scenarios_by_tc,
        )

        def make_table(tc_name: str) -> str:
            return (
                "<table>"
                f"<tr><td>No. Test Case</td><td><p>{tc_name}</p></td></tr>"
                "<tr><td>Function</td><td><p>Old Func</p></td></tr>"
                "<tr><td>Scenario</td><td><p>Old Scenario</p></td></tr>"
                "<tr><td>Pre Condition</td><td><p>Old Pre</p></td></tr>"
                "<tr><td>Input Data</td><td><p>Old Input</p></td></tr>"
                "<tr><td>Steps</td><td><p>Old Steps</p></td></tr>"
                "<tr><td>Expected Result</td><td><p>Old Expected</p></td></tr>"
                "<tr><td>Result</td><td><p>PASS | FAILED</p></td></tr>"
                "<tr><td>Screen Capture</td><td><p>keep capture</p></td></tr>"
                "<tr><td>Log &amp; Database</td><td><p>keep log</p></td></tr>"
                "</table>"
            )

        storage = make_table("TC001")
        sc1 = ScenarioData(
            tc_name="TC001",
            tc_display="TC001",
            function="NDS Nomor WNI",
            scenario="Inquiry prefix 620",
            pre_condition="1. Nomor HP sesuai",
            input_data="1. 62082xxx",
            steps="1. Input data\n2. Hit endpoint",
            expected_result="1. Gagal inquiry",
        )
        sc2 = ScenarioData(
            tc_name="TC002",
            tc_display="TC002",
            function="NDS Nomor LN",
            scenario="Inquiry prefix +60",
            pre_condition="1. Nomor LN aktif",
            input_data="1. +60123",
            steps="1. Input LN",
            expected_result="1. Sukses inquiry",
        )

        synced_before, mismatches_before, exists_before = check_tc_scenario_sync_status(storage, sc1)
        self.assertFalse(synced_before)
        self.assertTrue(exists_before)
        self.assertEqual(len(mismatches_before), 7)

        updated = update_scenarios_by_tc(storage, [sc1, sc2])
        # Verify TC001 is now synced and Row 9 & Row 10 were untouched
        synced_after, mismatches_after, _ = check_tc_scenario_sync_status(updated, sc1)
        self.assertTrue(synced_after)
        self.assertEqual(mismatches_after, [])
        self.assertIn("keep capture", updated)
        self.assertIn("keep log", updated)
        self.assertIn("<p>1. Input data<br />2. Hit endpoint</p>", updated)

        # Verify TC002 was appended and is also synced
        synced_sc2, mismatches_sc2, exists_sc2 = check_tc_scenario_sync_status(updated, sc2)
        self.assertTrue(exists_sc2)
        self.assertTrue(synced_sc2)
        self.assertEqual(mismatches_sc2, [])

    def test_layout_section_fills_empty_section_adds_new_section_and_relocates_outside_tables(self):
        import re
        from confluence_evidence import (
            LAYOUT_SECTION_RE,
            ScenarioData,
            check_tc_scenario_sync_status,
            update_scenarios_by_tc,
        )

        def make_table(tc_name: str) -> str:
            return (
                "<table>"
                f"<tr><td>No. Test Case</td><td><p>{tc_name}</p></td></tr>"
                "<tr><td>Function</td><td><p>Func</p></td></tr>"
                "<tr><td>Scenario</td><td><p>Scen</p></td></tr>"
                "<tr><td>Pre Condition</td><td><p>Pre</p></td></tr>"
                "<tr><td>Input Data</td><td><p>In</p></td></tr>"
                "<tr><td>Steps</td><td><p>Steps</p></td></tr>"
                "<tr><td>Expected Result</td><td><p>Exp</p></td></tr>"
                "<tr><td>Result</td><td><p>PASS | FAILED</p></td></tr>"
                "<tr><td>Screen Capture</td><td><p><br /></p></td></tr>"
                "<tr><td>Log &amp; Database</td><td><p><br /></p></td></tr>"
                "</table>"
            )

        # Page has 1 section with TC001, 2 empty sections, and TC002 misplaced outside </ac:layout>
        storage = (
            "<ac:layout>"
            f'<ac:layout-section ac:type="single"><ac:layout-cell>{make_table("TC001")}</ac:layout-cell></ac:layout-section>'
            '<ac:layout-section ac:type="single"><ac:layout-cell><p><br /></p></ac:layout-cell></ac:layout-section>'
            '<ac:layout-section ac:type="single"><ac:layout-cell><p><br /></p></ac:layout-cell></ac:layout-section>'
            "</ac:layout>"
            f"<p><br /></p>{make_table('TC002')}"
        )

        sc2 = ScenarioData("TC002", "TC002", "Func", "Scen", "Pre", "In", "Steps", "Exp")
        sc3 = ScenarioData("TC003", "TC003", "Func", "Scen 3", "Pre", "In", "Steps", "Exp")
        sc4 = ScenarioData("TC004", "TC004", "Func", "Scen 4", "Pre", "In", "Steps", "Exp")

        # TC002 is outside section -> must be detected as not synced
        is_synced_2, mismatches_2, _ = check_tc_scenario_sync_status(storage, sc2)
        self.assertFalse(is_synced_2)
        self.assertTrue(any("di luar section" in m for m in mismatches_2))

        updated = update_scenarios_by_tc(storage, [sc2, sc3, sc4])
        sections = list(LAYOUT_SECTION_RE.finditer(updated))
        # Total 4 sections: TC001 (existing), TC002 (relocated into empty section 1),
        # TC003 (created in empty section 2), TC004 (created in brand-new section 4 below)
        self.assertEqual(len(sections), 4)
        for idx, tc_id in enumerate(("TC001", "TC002", "TC003", "TC004")):
            self.assertIn(tc_id, sections[idx].group(0))
            self.assertEqual( len(re.findall(r"<table\b", sections[idx].group(0), flags=re.I)), 1)

        # No tables should remain outside </ac:layout>
        after_layout = updated.split("</ac:layout>")[-1]
        self.assertNotIn("<table", after_layout.lower())

    def test_spreadsheet_export_url_builder_and_bytes_reading(self):
        from confluence_evidence import build_spreadsheet_xlsx_export_url

        self.assertEqual(
            build_spreadsheet_xlsx_export_url(
                "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit?gid=0#gid=0"
            ),
            "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/export?format=xlsx",
        )
        self.assertEqual(
            build_spreadsheet_xlsx_export_url("1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"),
            "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/export?format=xlsx",
        )


if __name__ == "__main__":
    unittest.main()
