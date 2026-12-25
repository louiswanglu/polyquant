import unittest
from unittest.mock import Mock
import v6_view
import v7_view
from dashboard_nav import ICON_LINK, ICON_SVG


class DashboardIcon(unittest.TestCase):
    def test_header_on_both_versions(self):
        for doc in [v6_view.render({}, page) for page in v6_view.PAGES] + [v7_view.PAGE]:
            self.assertEqual(doc.count(ICON_LINK), 1)
            self.assertLess(doc.index(ICON_LINK), doc.index('<header class="pq-bar"'))
        self.assertIn("img-src 'self'", v6_view.View.HTML_CSP)

    def test_asset_independent_of_account_state(self):
        for path in ("/favicon.svg?v=1", "/favicon.ico"):
            request = Mock(path=path, headers={"Host":"127.0.0.1:18750"})
            v6_view.View.do_GET(request)
            self.assertEqual(request._send.call_args.args[:2], (ICON_SVG, "image/svg+xml"))
            self.assertIn('viewBox="0 0 32 32"', ICON_SVG)

    def test_invalid_host_still_rejected(self):
        request = Mock(path="/favicon.svg", headers={"Host":"invalid"})
        v6_view.View.do_GET(request)
        request.send_error.assert_called_once_with(404)
        request._send.assert_not_called()
