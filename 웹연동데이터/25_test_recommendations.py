import importlib, json,csv,unittest
from datetime import datetime
from pathlib import Path
m=importlib.import_module('24_recommendation_engine'); P=Path(__file__).parent
E=m.Engine(P); origins=json.loads((P/'22_network_validation.json').read_text())['origins']; rows=[]
def run(label, **kw):
    params=dict(departure=datetime.fromisoformat('2026-12-03T22:30:00+09:00'),origin_node=origins[0]['node'],limit=365);params.update(kw);r=E.recommend(**params); a=r['results']; top=a[0] if a else {};rows.append(dict(test=label,status=r['status'],candidates=len(a),scheduled_open=sum(x['status']=='scheduled_open' for x in a),registration_only=sum(x['status']=='registration_only' for x in a),top_name=top.get('facility_name',''),top_status=top.get('status',''),top_minutes=top.get('minutes','')));return r
for o in origins:
 for time in ('14:00','22:30','00:30'):
  for speed in (0.7,1.2):
   for purpose in ('prescription','product'):
    r=run(f"{o['name']} {time} {speed} {purpose}",origin_node=o['node'],departure=datetime.fromisoformat(f'2026-12-03T{time}:00+09:00'),speed=speed,purpose=purpose,product='타이레놀정 500mg',purchaser_age=30)
    assert all(not x['live_verified'] and not x['stock_verified'] for x in r['results'])
    if purpose=='prescription': assert all(x['category']!='medicine_store' for x in r['results'])
    assert all(x['status']!='scheduled_closed' for x in r['results'])
assert run('응급',urgent=True)['status']=='emergency'
assert run('자동차 미지원',mode='car')['status']=='unsupported_mode'
assert run('외부 좌표',origin_node=None,lon=129,lat=35)['status']=='origin_outside_network'
assert run('불명확 제품',purpose='store',product='감기약',purchaser_age=30)['status']=='clarify_product_or_purchaser'
assert run('12세 미만 구매자',purpose='store',product='타이레놀정 500mg',purchaser_age=11)['status']=='clarify_product_or_purchaser'
assert run('2포장 요청',purpose='store',product='타이레놀정 500mg',purchaser_age=30,packages=2)['status']=='clarify_product_or_purchaser'
r=run('등록 판매점',purpose='store',product='타이레놀정 500mg',purchaser_age=30); assert r['results'] and all(x['status']=='registration_only' for x in r['results'])
r=run('계단 태그 회피',avoid_steps=True);assert r['results'];
# Isolate schedule boundaries and conflict using fixtures, not facility claims.
p={'facility_type':'pharmacy','opening_schedule':{d:{'open_min':540,'close_min':1500} for d in m.DAYS}}
for label,t,expected in [('자정 통과','2026-12-03T00:30:00+09:00','scheduled_open'),('종료 임박','2026-12-03T00:55:00+09:00','closing_soon'),('종료 시각','2026-12-03T01:00:00+09:00','scheduled_closed')]:
 assert m.schedule(p,datetime.fromisoformat(t),set())[0]==expected; rows.append(dict(test=label,status='pass',top_status=expected))
p['schedule_conflict_requires_confirmation']=True;assert m.schedule(p,datetime.fromisoformat('2026-12-03T00:30:00+09:00'),set())[0]=='conflict_confirmation';rows.append(dict(test='시간표 충돌',status='pass',top_status='conflict_confirmation'))
with (P/'25_recommendation_test_results.csv').open('w',encoding='utf-8-sig',newline='') as f:
 w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
print('PASS',len(rows));print(rows[0],rows[4],rows[-6]);
