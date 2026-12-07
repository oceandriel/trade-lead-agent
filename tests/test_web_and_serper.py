"""Tests for Serper Maps normalization and HTML website/email extraction."""

from __future__ import annotations

import unittest

from trade_agent.serper_maps import build_dedup_key, normalize_serper_place
from trade_agent.web_analyzer import analyze_website, is_valid_business_email


class TestSerperAndWebAnalyzer(unittest.TestCase):
    def test_serper_normalization_and_dedup_key(self) -> None:
        item = {
            "title": "EuroVolt Wholesale GmbH",
            "address": "Berlin, Germany",
            "phoneNumber": "+49 30 998877",
            "website": "https://www.eurovolt.de",
            "type": "Electrical supply store",
            "rating": 4.7,
            "ratingCount": 42,
            "cid": "987654321",
        }
        self.assertEqual(build_dedup_key(item), "cid:987654321")
        norm = normalize_serper_place(item, search_query="led distributor", country="Germany")
        self.assertEqual(norm["name"], "EuroVolt Wholesale GmbH")
        self.assertEqual(norm["reviews_count"], 42)
        self.assertEqual(norm["country"], "Germany")

    def test_email_filtering(self) -> None:
        self.assertTrue(is_valid_business_email("sales@eurovolt.de"))
        self.assertFalse(is_valid_business_email("noreply@eurovolt.de"))
        self.assertFalse(is_valid_business_email("icon@2x.png"))
        self.assertFalse(is_valid_business_email("user@wixpress.com"))

    def test_analyze_website_crawls_contact_page_and_ranks_emails(self) -> None:
        pages = {
            "https://eurovolt.de": (
                "https://eurovolt.de",
                """
                <html>
                  <head>
                    <title>EuroVolt B2B Electrical & LED Wholesale</title>
                    <meta name="description" content="Leading wholesale distributor of industrial lighting in Germany." />
                  </head>
                  <body>
                    <h1>Welcome to EuroVolt</h1>
                    <p>We supply commercial LED systems to contractors.</p>
                    <p>General inbox: info@eurovolt.de or backup@gmail.com</p>
                    <a href="/contact">Contact Us</a>
                    <img src="logo@2x.png" />
                  </body>
                </html>
                """,
            ),
            "https://eurovolt.de/contact": (
                "https://eurovolt.de/contact",
                """
                <html>
                  <body>
                    <h2>Purchasing & Export</h2>
                    <a href="mailto:sales@eurovolt.de?subject=Inquiry">Email Sales</a>
                    <p>Privacy: privacy@eurovolt.de</p>
                  </body>
                </html>
                """,
            ),
        }

        def fake_fetcher(url: str, timeout: int = 12) -> tuple[str, str]:
            if url not in pages:
                raise OSError("404")
            return pages[url]

        result = analyze_website("eurovolt.de", fetcher=fake_fetcher)
        self.assertEqual(result.status, "crawled")
        self.assertEqual(result.pages_crawled, 2)
        self.assertEqual(result.best_email, "sales@eurovolt.de")
        found_addrs = [e["email"] for e in result.emails]
        self.assertIn("info@eurovolt.de", found_addrs)
        self.assertIn("backup@gmail.com", found_addrs)
        self.assertTrue(found_addrs.index("sales@eurovolt.de") < found_addrs.index("backup@gmail.com"))


if __name__ == "__main__":
    unittest.main()
