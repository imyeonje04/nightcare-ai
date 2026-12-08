"""Offline prototype: schedule-based facility candidates, not live opening or clinical advice."""
import json, math, re
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import networkx as nx
from pyproj import Transformer
from scipy.spatial import cKDTree
KST=ZoneInfo('Asia/Seoul')
DAYS=('mon','tue','wed','thu','fri','sat','sun')

def norm(s): return re.sub(r'\s+','',str(s)).casefold()

def schedule(p, arrival, holiday_dates, buffer=10):
    if p['facility_type']=='medicine_store': return 'registration_only',None
    intervals=[]; unknown=False; conflict=p.get('schedule_conflict_requires_confirmation',False)
    day=arrival.date()
    for offset in (-1,0):
        d=day+timedelta(days=offset); base=datetime.combine(d,datetime.min.time(),KST)
        s=(p.get('opening_schedule') or {}).get('holiday' if d.isoformat() in holiday_dates else DAYS[d.weekday()],{})
        a,b=s.get('open_min'),s.get('close_min')
        if a is not None and b is not None and b>a:
            intervals.append((base+timedelta(minutes=a),base+timedelta(minutes=b),'api'))
        else: unknown=True
        start,end=p.get('public_night_schedule_start_min'),p.get('public_night_schedule_end_min')
        if p.get('public_night_schedule_days')=='daily' and start is not None and end is not None and (p.get('public_night_schedule_valid_from') or '9999')<=d.isoformat()<=(p.get('public_night_schedule_valid_to') or ''):
            if end<=start: end+=1440
            intervals.append((base+timedelta(minutes=start),base+timedelta(minutes=end),'official'))
    active=[(b,src) for a,b,src in intervals if a<=arrival<b]
    if active:
        end=max(b for b,_ in active); remain=(end-arrival).total_seconds()/60
        if conflict: return 'conflict_confirmation',remain
        return ('closing_soon' if remain<buffer else 'scheduled_open'),remain
    # Missing prior-day schedule might contain an overnight interval; avoid false closure.
    return ('unknown_hours' if unknown else 'scheduled_closed'),None

class Engine:
    def __init__(self, folder):
        p=Path(folder); self.features=json.loads((p/'19_facilities_routing_ready.geojson').read_text(encoding='utf-8'))['features']; self.g=nx.read_graphml(p/'20_walking_network_graph.graphml'); self.nodes=[n for n,d in self.g.nodes(data=True) if d.get('kind')=='road']; self.tree=cKDTree([(self.g.nodes[n]['x'],self.g.nodes[n]['y']) for n in self.nodes]); self.transform=Transformer.from_crs(4326,5179,always_xy=True)
        designated = [item for item in json.loads((p / '13_safety_medicines.json').read_text(encoding='utf-8'))['products']
                      if item.get('registered_store_sale_designated')]
        self.products = {norm(item['product_name']) for item in designated}
        self.store_categories = {item['category'] for item in designated}
        self.facilities_by_id = {feature['properties']['facility_id']: feature for feature in self.features}

    def apply_store_registry(self, registry):
        """Update the service list while reusing coordinates for matched buildings."""
        pharmacies = [feature for feature in self.features
                      if feature['properties']['facility_type'] != 'medicine_store']
        stores = []
        for row in registry['stores']:
            original = self.facilities_by_id[row['facility_id']]
            props = {**original['properties'], 'name': row['name'], 'facility_name': row['name'],
                     'address': row['address'], 'phone': row.get('phone'),
                     'registration_status': '성남시 보건소 공개 목록 등재',
                     'data_source': '성남시 보건소 등록 목록 · 경기데이터드림 주소 좌표',
                     'data_reference_date': registry['checked_on'] + ' 조회'}
            stores.append({**original, 'properties': props})
        self.features = pharmacies + stores
        self.facilities_by_id = {feature['properties']['facility_id']: feature for feature in self.features}

    def recommend(self, *, departure, purpose='pharmacy', product='', purchaser_age=None, packages=1, origin_node=None, lon=None, lat=None, speed=0.7, avoid_steps=False, holiday_dates=None, urgent=False, mode='walk', limit=5, buffer=10, include_closed=False, facility_id=None, cost='length_m', origin_segment=None, related_category=None):
        if urgent: return {'status':'emergency','message':'119 응급의료 안내 우선','results':[]}
        if mode!='walk': return {'status':'unsupported_mode','results':[]}
        if not math.isfinite(speed) or not 0.3<=speed<=2.5: raise ValueError('invalid walking speed')
        if departure.tzinfo is None: raise ValueError('timezone required')
        departure=departure.astimezone(KST); holiday_dates=set(holiday_dates or [])
        if purpose not in {'pharmacy','prescription','product','store','unknown_medicine'}: raise ValueError('invalid purpose')
        verified_product = norm(product) in self.products and purchaser_age is not None and purchaser_age >= 12
        category_candidate = related_category in self.store_categories and (purchaser_age is None or purchaser_age >= 12)
        allow_store = purpose in {'product', 'store'} and packages == 1 and (verified_product or category_candidate)
        if purpose=='store' and not allow_store: return {'status':'clarify_product_or_purchaser','results':[]}
        offset=0.
        if origin_segment is not None:
            u, v, key, x, y, offset, ratio = origin_segment
            edge = self.g[u][v][key]
            if avoid_steps and edge['steps']:
                return {'status':'origin_profile_unavailable','results':[]}
            starts = [(u, ratio, edge), (v, 1-ratio, edge)]
            # Starting exactly at an endpoint already permits travel along the full segment.
            starts = [start for start in starts if start[1] <= 1e-8] or starts
        elif origin_node is None:
            if lon is None or lat is None or not (-180<=lon<=180 and -90<=lat<=90): raise ValueError('valid origin required')
            x,y=self.transform.transform(lon,lat); offset,i=self.tree.query([x,y]); origin_node=self.nodes[i]
        elif origin_node not in self.g or self.g.nodes[origin_node].get('kind') not in {'road','origin'}: raise ValueError('invalid origin node')
        if offset>75: return {'status':'origin_outside_network','results':[]}
        g=nx.subgraph_view(self.g,filter_edge=lambda u,v,k: not (avoid_steps and self.g[u][v][k].get('steps',False)))
        if origin_segment is None:
            starts = [(origin_node, 0, {'length_m': 0, cost: 0})]
        features = self.features
        target = None
        if facility_id is not None:
            feature = self.facilities_by_id.get(facility_id)
            props = feature['properties'] if feature else {}
            target = props.get('routing_node_id')
            if not props.get('network_coordinate_eligible_provisional') or not props.get('network_snap_eligible') or target not in g:
                starts = ()
            features = (feature,) if feature else ()
        legs = []
        for start, fraction, edge in starts:
            if target is None:
                distances, paths = nx.single_source_dijkstra(g, start, weight=cost)
            else:
                try:
                    distance, path = nx.single_source_dijkstra(g, start, target=target, weight=cost)
                except nx.NetworkXNoPath:
                    continue
                distances, paths = {target: distance}, {target: path}
            legs.append((distances, paths, edge[cost]*fraction, edge['length_m']*fraction))
        rows=[]; excluded={}
        def skip(reason): excluded[reason]=excluded.get(reason,0)+1
        for f in features:
            p=f['properties']; store=p['facility_type']=='medicine_store'; node=p.get('routing_node_id')
            if (store and not allow_store) or (purpose=='store' and not store): skip('scope'); continue
            if not p.get('network_coordinate_eligible_provisional'): skip('coordinate_review'); continue
            options = [(distances[node] + weighted_partial, paths[node], physical_partial)
                       for distances, paths, weighted_partial, physical_partial in legs if node in distances]
            if not p.get('network_snap_eligible') or not options: skip('route_unavailable'); continue
            weight, path, partial = min(options, key=lambda option: option[0])
            distance=weight+offset if cost == 'length_m' else offset+partial+sum(
                min(g[u][v].values(), key=lambda edge: edge[cost])['length_m'] for u,v in zip(path,path[1:])
            )
            minutes=distance/speed/60; arrival=departure+timedelta(minutes=minutes); status,remain=schedule(p,arrival,holiday_dates,buffer)
            if status=='scheduled_closed' and not include_closed: skip(status); continue
            rows.append({'facility_id':p['facility_id'],'facility_name':p['facility_name'],'category':p['facility_category'],'address':p.get('address'),'phone':p.get('phone'),'distance_m':round(distance,2),'minutes':round(minutes,2),'arrival':arrival.isoformat(),'status':status,'remaining_minutes':None if remain is None else round(remain,2),'live_verified':False,'stock_verified':False,'path_nodes':path,'origin_part_m':partial})
        rank={'scheduled_open':0,'closing_soon':1,'conflict_confirmation':2,'unknown_hours':3,'registration_only':3,'scheduled_closed':4}
        rows.sort(key=lambda r:(rank[r['status']],r['minutes'],r['facility_id']))
        return {'status':'ok' if rows else 'no_candidate','origin_connector_m':round(float(offset),2),'excluded':excluded,'results':rows[:limit],'notice':'시간표 기반 후보이며 실제 영업·재고 미확인. 공휴일 날짜 목록은 호출자가 제공. 연결 구간 및 계단 태그의 현장 검증 없음.'}
