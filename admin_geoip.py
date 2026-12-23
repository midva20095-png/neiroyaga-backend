"""Local DB-IP MMDB lookup. No IP storage or remote lookup of visitor addresses."""
import ipaddress
import os
import threading
import time

class LocalGeoIP:
    def __init__(self, path=None, opener=None):
        self.path=path if path is not None else os.getenv("SUPPORT_GEOIP_DB","")
        self.opener=opener
        self.reader=None
        self.signature=None
        self.retry_at=0.0
        self.lock=threading.Lock()

    def _open(self,path):
        if self.opener is not None:
            return self.opener(path)
        import maxminddb
        return maxminddb.open_database(path,mode=maxminddb.MODE_MMAP)

    def lookup(self,raw):
        if not self.path or not isinstance(raw,str) or len(raw)>64:
            return None
        try:
            ip=ipaddress.ip_address(raw.strip())
            if isinstance(ip,ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip=ip.ipv4_mapped
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                return None
        except ValueError:
            return None
        with self.lock:
            now=time.monotonic()
            if self.reader is None and now<self.retry_at:
                return None
            try:
                st=os.stat(self.path)
                signature=(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns)
                if signature!=self.signature or self.reader is None:
                    new=self._open(self.path)
                    previous=self.reader
                    self.reader=new
                    self.signature=signature
                    if previous:
                        previous.close()
                record=self.reader.get(str(ip)) or {}
                country=record.get("country") or {}
                city=record.get("city") or {}
                code=country.get("iso_code")
                if not isinstance(code,str) or len(code)!=2 or not code.isascii() or not code.isalpha():
                    return None
                def name(obj):
                    names=obj.get("names") or {}
                    value=names.get("ru") or names.get("en") or ""
                    return value[:120] if isinstance(value,str) else ""
                return {"country_code":code.upper(),"country":name(country) or code.upper(),"city":name(city)}
            except Exception:
                self.retry_at=now+60
                return None

    def from_headers(self,headers):
        # Railway documents X-Real-IP as remote client IP. Ignore arbitrary X-Forwarded-For chains.
        # Explicit opt-in: this information is advisory, never an authentication/risk decision.
        if os.getenv("SUPPORT_GEOIP_TRUST_RAILWAY")!="1" or not os.getenv("RAILWAY_ENVIRONMENT_ID"):
            return None
        import site_gateway
        return self.lookup(site_gateway.client_ip(headers) or headers.get("x-real-ip",""))
