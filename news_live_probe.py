import urllib.request, xml.etree.ElementTree as ET
base='https://babayagaland.ru'
try:
 with urllib.request.urlopen(base+'/rss-feed-626312065851.xml',timeout=15) as r: root=ET.fromstring(r.read())
 items=root.findall('./channel/item')
 print('NEWS LIVE COUNT',len(items),flush=True)
 for item in items[:10]:
  enc=item.find('enclosure')
  if enc is None:
   print('NEWS LIVE NO COVER',item.findtext('guid'),flush=True);continue
  url=enc.get('url','')
  if not url.startswith(base+'/site-news/cover/'):print('NEWS LIVE UNEXPECTED COVER URL',flush=True);continue
  try:
   with urllib.request.urlopen(url,timeout=10) as r:
    data=r.read(393217);print('NEWS LIVE COVER',item.findtext('guid'),r.status,r.headers.get('Content-Type'),len(data),data[:4]==b'RIFF' and data[8:12]==b'WEBP',flush=True)
  except Exception as e:print('NEWS LIVE COVER ERROR',item.findtext('guid'),str(e),flush=True)
except Exception as e:print('NEWS LIVE PROBE ERROR',str(e),flush=True)
