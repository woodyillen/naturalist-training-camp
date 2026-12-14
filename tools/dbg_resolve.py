# -*- coding: utf-8 -*-
"""调试 resolve_taxon"""
import sys, os, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import ingest_engine as E
import parse_entries as PE
import ocr_engine

eng = E.IngestEngine()
c = eng.conn()
lines = ocr_engine.cluster_lines(ocr_engine.ocr_page(
    os.path.join(E.WORK, 'p0011.jpg'), min_conf=0.55))
entries = PE.parse_page_lines(lines)

prefix_index = {}
latin_strings = []
known_genera = set()
eng._load_known_genera(c, known_genera)

for e in entries[:8]:
    lat = eng._normalize_entry_latin(e.get('latin'), prefix_index, known_genera)
    print('latin ->', repr(lat), type(lat))
    try:
        r = eng.resolve_taxon(c, lat, e.get('zh'), e.get('kind') or 'species')
        print('   resolve ->', r)
    except Exception:
        traceback.print_exc()
        break
c.close()
