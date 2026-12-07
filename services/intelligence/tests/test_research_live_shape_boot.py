import unittest
from intelligence.research_live_shape_boot import verify_private_routes


class PrivateRouteTests(unittest.TestCase):
    def test_single_connected_route(self):
        verify_private_routes([{"dst":"10.252.222.0/24","scope":"link","dev":"eth0"}],"10.252.222.0/24")

    def test_route_drift_rejected(self):
        valid={"dst":"10.252.222.0/24","scope":"link","dev":"eth0"}
        for routes in ([],[valid,{"dst":"default","gateway":"10.252.222.1"}],
                       [{**valid,"gateway":"10.252.222.1"}],[{**valid,"dst":"10.0.0.0/8"}],
                       [{**valid,"scope":"global"}]):
            with self.subTest(routes=routes),self.assertRaises(ValueError):
                verify_private_routes(routes,"10.252.222.0/24")


if __name__=="__main__":unittest.main()
