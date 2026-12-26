# -*- coding: utf-8 -*-
"""Ten explicitly selected public reference documents; no timetable API access."""
import time
from pilot_fetch import fetch,ROOT
REFERENCES={
 'G1':'https://gaotiekaki.app/train/g1/',
 'G4':'https://m.icauto.com.cn/chuxing/gt_31.html',
 'G140':'https://train.qunar.com/train/timetable/G140?date=2026-10-20',
 'D535':'https://train.hao86.com/D535/',
 'C1037':'https://train.qunar.com/train/timetable/C1037?date=2026-10-14',
 'K271':'https://www.gaotie.com.cn/checi/K271.html',
 'T110':'https://zh.wikipedia.org/wiki/T109/110%E6%AC%A1%E5%88%97%E8%BD%A6',
 'T5601':'https://www.modiauto.com.cn/cx/train_t5601.html',
 'Z601':'https://www.crecc.com/huoche/z601.html',
 '6245':'https://bkso.baidu.com/item/6245%E6%AC%A1%E5%88%97%E8%BD%A6/19242179',
}
if __name__=='__main__':
    for code,url in REFERENCES.items():
        if not (ROOT/'sources'/('train_'+code+'.html.receipt.json')).exists():
            fetch('train_'+code+'.html',url);time.sleep(1)
