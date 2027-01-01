from datetime import date
from io import BytesIO
from pathlib import Path
import sys
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from gdo_archive import classify, latest
import macro_sources as m


class ArchiveTests(unittest.TestCase):
    def test_dates_bound_to_exact_product_member(self):
        index = b'href="spa01_m_gdo_20260101_20261211_t.zip"'
        def read(name, today=date(2027, 1, 1)):
            data = BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                z.writestr(name, b"fixture")
            return latest("shortTerm", today, lambda url, tail=False: data.getvalue() if tail else index)
        member = "spa01_m_gdo_20261211_t_200_z01.tif"
        self.assertEqual(read(member)[0], "2026-12-11")
        for wrong in (member.replace("1211", "1201"), member.replace("01_m", "06_m"),
                      member.replace("_200", "_100")):
            with self.assertRaises(ValueError):
                read(wrong)
        with self.assertRaises(ValueError):
            read(member, date(2026, 12, 10))
        with self.assertRaises(zipfile.BadZipFile):
            latest("shortTerm", date(2027, 1, 1), lambda *args: index)

    def test_missing_is_not_normal_or_safe(self):
        for key in ("shortTerm", "longTerm", "impactRisk"):
            self.assertEqual(classify(key, float("nan")), "no-data")
        self.assertEqual(classify("impactRisk", 0), "no-hotspot")
        with self.assertRaises(ValueError):
            classify("impactRisk", 4)
        for value, label in [(-2,"extremely-dry"), (-1.5,"severely-dry"), (-1,"moderately-dry"),
                             (0,"near-normal"), (1,"moderately-wet"), (1.5,"very-wet"), (2,"extremely-wet")]:
            self.assertEqual(classify("shortTerm", value), label)

    def test_workbook_only_after_transport_failures(self):
        with patch.object(m, "download", side_effect=[TimeoutError(), TimeoutError(), b"book"]), \
             patch.object(m, "parse_eia_workbook", return_value={"headline":{"period":"2026-11"}}) as parse:
            self.assertEqual(m.fetch_eia()["source"]["downloadUrl"], m.EIA_XLS_URL)
            parse.assert_called_once_with(b"book")
        with patch.object(m, "download", side_effect=[TimeoutError(), b"wrong series"]) as get:
            with self.assertRaises(ValueError):
                m.fetch_eia()
            self.assertEqual(get.call_count, 2)

    def test_datahub_requires_matching_continuous_monthly_history(self):
        from datetime import date
        months = [f"{1987+i//12}-{i%12+1:02d}" for i in range(4,17)]
        old = {"data":{"monthly":[{"month": m, "brent":20} for m in months[:-1]]}}
        csv = ("Date,Price\n" + "".join(f"{m}-15,20.00\n" for m in months)).encode()
        with patch.object(m, "download", side_effect=[TimeoutError()]*3+[csv]):
            result = m.fetch_eia(old)
        self.assertEqual(result["source"]["mirror"], "DataHub")
        self.assertEqual(result["source"]["period"], "1988-05")
        for bad in [csv.replace(b"20.00", b"21.00", 1), csv.replace(b"-15", b"-01"),
                    csv.replace(b"1988-04-15,20.00\n", b""), csv.replace(b"Price", b"WTI")]:
            with self.assertRaises(ValueError):
                m.parse_datahub_brent(bad, old)
        with self.assertRaises(ValueError):
            m.parse_datahub_brent(csv, None)
        with self.assertRaises(ValueError):
            m.parse_datahub_brent(csv, old, date(1988, 5, 20))
