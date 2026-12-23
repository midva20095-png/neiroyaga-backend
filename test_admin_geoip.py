"""Offline lookup tests: never contact a geolocation API."""
import os
import tempfile
import unittest
from unittest.mock import patch
from admin_geoip import LocalGeoIP

class Reader:
    def __init__(self):
        self.calls=[]
    def get(self,ip):
        self.calls.append(ip)
        return {"country":{"iso_code":"RU","names":{"ru":"Россия"}},"city":{"names":{"en":"Moscow"}}}
    def close(self):
        pass

class GeoIPTests(unittest.TestCase):
    def test_disabled_and_invalid(self):
        geo=LocalGeoIP(path="")
        self.assertIsNone(geo.lookup("8.8.8.8"))
        with tempfile.NamedTemporaryFile() as f:
            reader=Reader()
            geo=LocalGeoIP(path=f.name,opener=lambda _:reader)
            for ip in ("127.0.0.1","10.1.1.1","::1","224.0.0.1","8.8.8.8, 9.9.9.9","garbage"):
                self.assertIsNone(geo.lookup(ip))
            self.assertEqual(reader.calls,[])
            self.assertEqual(geo.lookup("8.8.8.8"),{"country_code":"RU","country":"Россия","city":"Moscow"})
            self.assertEqual(reader.calls,["8.8.8.8"])

    def test_railway_explicit_trust_and_no_forwarded_chain(self):
        with tempfile.NamedTemporaryFile() as f:
            reader=Reader()
            geo=LocalGeoIP(path=f.name,opener=lambda _:reader)
            with patch.dict(os.environ,{},clear=True):
                self.assertIsNone(geo.from_headers({"x-real-ip":"8.8.8.8"}))
            with patch.dict(os.environ,{"SUPPORT_GEOIP_TRUST_RAILWAY":"1","RAILWAY_ENVIRONMENT_ID":"test"},clear=True):
                self.assertIsNone(geo.from_headers({"x-forwarded-for":"8.8.8.8"}))
                self.assertEqual(geo.from_headers({"x-real-ip":"8.8.8.8"})["country_code"],"RU")
                self.assertEqual(reader.calls,["8.8.8.8"])
            with patch.dict(os.environ,{"SUPPORT_GEOIP_TRUST_RAILWAY":"1","RAILWAY_ENVIRONMENT_ID":"test","SITE_GATEWAY_KEY":"g"*32},clear=True):
                self.assertEqual(geo.from_headers({"x-ny-gateway-key":"g"*32,"x-ny-client-ip":"1.1.1.1","x-real-ip":"8.8.8.8"})["country_code"],"RU")
                self.assertEqual(reader.calls[-1],"1.1.1.1")
                self.assertEqual(geo.from_headers({"x-ny-gateway-key":"bad","x-ny-client-ip":"1.0.0.1","x-real-ip":"8.8.4.4"})["country_code"],"RU")
                self.assertEqual(reader.calls[-1],"8.8.4.4")
    def test_missing_file(self):
        geo=LocalGeoIP(path="/nonexistent/geo.mmdb")
        self.assertIsNone(geo.lookup("8.8.8.8"))
        self.assertIsNone(geo.lookup("8.8.8.8"))
