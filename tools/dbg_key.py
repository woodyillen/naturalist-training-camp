# -*- coding: utf-8 -*-
"""调试 species_key"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import ingest_engine as E
import parse_entries as PE
import ocr_engine

lines = ocr_engine.cluster_lines(ocr_engine.ocr_page(
    os.path.join(E.WORK, 'p0011.jpg'), min_conf=0.55))
entries = PE.parse_page_lines(lines)
for e in entries[:8]:
    print(repr(e.get('zh')), '|', repr(e.get('latin')), '|', repr(e.get('kind')),
          '|', repr(e.get('authority')))
    try:
        print('   key =', E.species_key(e.get('latin'), e.get('zh')))
    except Exception as ex:
        print('   ERR', ex)
