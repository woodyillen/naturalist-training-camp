# -*- coding: utf-8 -*-
"""定位 (None, None) 来源"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import process_book as PB
import split_latin as SL

print('PB.normalize_latin("Homidia similis") ->', repr(PB.normalize_latin('Homidia similis')))
print('PB.normalize_latin("Anaxparthenopejulis") ->', repr(PB.normalize_latin('Anaxparthenopejulis')))
print('PB.normalize_latin("Collembola") ->', repr(PB.normalize_latin('Collembola')))
print()
print('PB.split_latin_name("Homidia similis", {}, None) ->', repr(PB.split_latin_name('Homidia similis', {}, None)))
print('SL.split_binomial("Homidia similis", {}, None) ->', repr(SL.split_binomial('Homidia similis', {}, None)))
print()
import inspect
src = inspect.getsource(PB.normalize_latin)
print(src)
