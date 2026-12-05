"""Read-only source audit; no shortest paths, accessibility scores or optimization.

Run: .venv/Scripts/python.exe scripts/network_qa.py
Dependencies: scripts/network_qa_requirements.txt
"""
from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import platform
import sqlite3
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
import xml.etree.ElementTree as ET

import networkx as nx
import pyproj
import shapely
from pyproj import Transformer
from shapely import from_wkb
from shapely.geometry import Point, LineString
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / 'data' / 'raw'
OUT = ROOT / 'results' / 'qa'
ROAD_LAYER = 'OSM_보행도로망_2차정제'
GRID_LAYER = '연구지역_100m_중심점'
PHARM_LAYER = '일반약국_1km_분석용'
SPEED = 0.7
MAX_CONNECT = 30.0
EPS = 1e-7  # numeric comparison only; no metre-scale topology snapping
RESTRICTED = {'private', 'permit', 'residents', 'no', 'customers', 'delivery'}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_csv(name, rows, fields=None):
    rows = list(rows)
    fields = fields or list(dict.fromkeys(k for r in rows for k in r))
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def gpkg_geom(blob):
    if blob is None:
        return None
    if blob[:2] != b'GP':
        raise ValueError('Not a GeoPackage geometry')
    envelope = (blob[3] >> 1) & 7
    sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    return from_wkb(blob[8 + sizes[envelope]:])


def load_layer(path, name):
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as c:
        c.row_factory = sqlite3.Row
        srid = c.execute('SELECT srs_id FROM gpkg_geometry_columns WHERE table_name=?', (name,)).fetchone()[0]
        if srid != 5179:
            raise ValueError(f'{name}: expected EPSG:5179, got {srid}')
        rows = [dict(r) for r in c.execute('SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY fid')]
    for r in rows:
        r['geometry'] = gpkg_geom(r.pop('geom'))
    return rows


def txt(v):
    return str(v or '').strip().lower()


def active(v):
    return txt(v) not in {'', 'no', 'false', '0'}


def vertical(r):
    """Keep building passages at surface; missing layer inferred only for audit."""
    bridge = active(r.get('bridge'))
    tunnel = active(r.get('tunnel')) and txt(r.get('tunnel')) != 'building_passage'
    raw = txt(r.get('layer'))
    try:
        layer = float(raw) if raw else (1.0 if bridge else -1.0 if tunnel else 0.0)
    except ValueError:
        layer = raw  # unrecognized values cannot equal normal ground layer
    return layer, bridge, tunnel, txt(r.get('level'))


def restriction(r):
    f, a = txt(r.get('foot')), txt(r.get('access'))
    if f in {'no', 'private', 'permit', 'residents'}:
        return '보행 제한: foot=' + f
    if a in RESTRICTED:
        return '출입 제한 검토: access=' + a
    return ''


def compatible(a, b):
    av, bv = vertical(a), vertical(b)
    return av[:3] == bv[:3] and (not av[3] or not bv[3] or av[3] == bv[3])


def endpoint_transition(a, b):
    av, bv = vertical(a), vertical(b)
    # Bridge-to-surface or tunnel-to-surface shared ENDPOINTS can be portals.
    # Not bridge-to-tunnel, not two distinct elevated/underground levels.
    if av[3] and bv[3] and av[3] != bv[3]:
        return False
    ag = av[:3] == (0.0, False, False)
    bg = bv[:3] == (0.0, False, False)
    return ag != bg and ((av[1] or av[2]) or (bv[1] or bv[2]))


class DSU:
    def __init__(self):
        self.p = []
    def new(self):
        i = len(self.p)
        self.p.append(i)
        return i
    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x
    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[b] = a


def intersection_points(g):
    if g.is_empty:
        return []
    if g.geom_type == 'Point':
        return [g]
    if g.geom_type in {'MultiPoint', 'GeometryCollection', 'MultiLineString'}:
        return [p for sub in g.geoms for p in intersection_points(sub)]
    if g.geom_type == 'LineString':
        return [Point(g.coords[0]), Point(g.coords[-1])]
    return []


def build_topology(roads):
    dsu, strict = DSU(), DSU()
    occurrences = defaultdict(list)
    node_ids, coords = {}, {}
    for i, r in enumerate(roads):
        ids = []
        cc = list(r['geometry'].coords)
        for k, xy in enumerate(cc):
            idx = dsu.new()
            assert strict.new() == idx
            xy = tuple(xy[:2])
            coords[idx] = xy
            ids.append(idx)
            occurrences[xy].append((i, k, idx, k in (0, len(cc)-1)))
        node_ids[i] = ids
    joins = []
    accepted = set()
    for xy, occ in occurrences.items():
        for a, b in itertools.combinations(occ, 2):
            i, _, ni, ei = a
            j, _, nj, ej = b
            if i == j:
                dsu.union(ni, nj)
                strict.union(ni, nj)
                continue
            same = compatible(roads[i], roads[j])
            portal = not same and ei and ej and endpoint_transition(roads[i], roads[j])
            if same or portal:
                dsu.union(ni, nj)
                if same:
                    strict.union(ni, nj)
                accepted.add((min(i,j), max(i,j), xy))
            joins.append({'road_a_fid': roads[i]['fid'], 'road_b_fid': roads[j]['fid'],
                          'x': xy[0], 'y': xy[1], 'end_a': ei, 'end_b': ej,
                          'decision': 'shared_vertex' if same else 'endpoint_portal_provisional' if portal else 'blocked_vertical_conflict',
                          'a_vertical': str(vertical(roads[i])), 'b_vertical': str(vertical(roads[j]))})
    write_csv('junction_decisions.csv', joins)
    geoms = [r['geometry'] for r in roads]
    tree = STRtree(geoms)
    crossings, overlaps = [], []
    for i, g in enumerate(geoms):
        for j in tree.query(g, predicate='intersects'):
            j = int(j)
            if j <= i:
                continue
            inter = g.intersection(geoms[j])
            if inter.length > EPS:
                overlaps.append({'road_a_fid':roads[i]['fid'],'road_b_fid':roads[j]['fid'],
                                 'overlap_length_m':inter.length,'same_vertical_tags':compatible(roads[i],roads[j]),
                                 'a_vertical':str(vertical(roads[i])),'b_vertical':str(vertical(roads[j])),
                                 'wkt':inter.wkt})
            for p in intersection_points(inter):
                xy = (p.x, p.y)
                if (i,j,xy) in accepted:
                    continue
                crossings.append({'road_a_fid':roads[i]['fid'], 'road_b_fid':roads[j]['fid'],
                                  'x':p.x,'y':p.y,'intersection_type':inter.geom_type,
                                  'reason':'vertical_conflict' if not compatible(roads[i], roads[j]) else 'no_accepted_shared_vertex',
                                  'a_vertical':str(vertical(roads[i])), 'b_vertical':str(vertical(roads[j])),
                                  'a_highway':roads[i].get('highway'),'b_highway':roads[j].get('highway')})
    write_csv('unconnected_intersections_review.csv',crossings)
    write_csv('overlapping_roads_review.csv',overlaps,
              ['road_a_fid','road_b_fid','overlap_length_m','same_vertical_tags','a_vertical','b_vertical','wkt'])

    def graph_for(included, union):
        g = nx.MultiGraph()
        road_nodes = {}
        for i in included:
            ids = node_ids[i]
            road_nodes[i] = union.find(ids[0])
            for a, b in zip(ids, ids[1:]):
                length = math.dist(coords[a], coords[b])
                if length <= EPS:
                    continue
                u, v = union.find(a), union.find(b)
                g.add_node(u, x=coords[a][0], y=coords[a][1])
                g.add_node(v, x=coords[b][0], y=coords[b][1])
                g.add_edge(u,v,road_index=i,road_fid=roads[i]['fid'],length_m=length,
                           walk_seconds=length/SPEED)
        components = sorted(nx.connected_components(g), key=lambda s:(-len(s), min(s)))
        node_comp = {n:k+1 for k,s in enumerate(components) for n in s}
        road_comp = {i:node_comp[n] for i,n in road_nodes.items() if n in node_comp}
        return g, components, road_comp

    all_idx = list(range(len(roads)))
    public_idx = [i for i,r in enumerate(roads) if not restriction(r)]
    # Build AFTER exclusion: a restricted road must never act as a transit bridge.
    graphs = {'all':graph_for(all_idx,dsu), 'public':graph_for(public_idx,dsu),
              'strict_public':graph_for(public_idx,strict)}
    # DSU merges only collocated vertices; excluded roads have no edges, so cannot
    # transmit connectivity along themselves. Shared junctions remain collocated.
    for label,(g,cs,rc) in graphs.items():
        rows=[]
        for k,s in enumerate(cs,1):
            es = list(g.subgraph(s).edges(keys=True,data=True))
            members = {d['road_index'] for _,_,_,d in es}
            rows.append({'component_id':k,'node_count':len(s),'edge_count':len(es),
                         'road_feature_count':len(members),'length_m':sum(d['length_m'] for _,_,_,d in es),
                         'min_x':min(g.nodes[n]['x'] for n in s),'min_y':min(g.nodes[n]['y'] for n in s),
                         'max_x':max(g.nodes[n]['x'] for n in s),'max_y':max(g.nodes[n]['y'] for n in s)})
        write_csv('components_'+label+'.csv',rows)
    g,cs,rc = graphs['public']
    edge_rows=[]
    for u,v,k,d in g.edges(keys=True,data=True):
        edge_rows.append({'u':u,'v':v,'edge_key':k,'road_fid':d['road_fid'],
                          'component_id':rc[d['road_index']], 'length_m':d['length_m'],
                          'walk_seconds_at_0_7_mps':d['walk_seconds'],
                          'wkt':LineString([(g.nodes[u]['x'],g.nodes[u]['y']),(g.nodes[v]['x'],g.nodes[v]['y'])]).wkt})
    write_csv('network_edges_public.csv',edge_rows)
    write_csv('network_nodes_public.csv',({'node_id':n,**d,'degree':g.degree(n)} for n,d in g.nodes(data=True)))
    write_csv('road_components.csv',({'fid':r['fid'],'osm_id':r.get('osm_id'),
              'all_component':graphs['all'][2].get(i),'public_component':rc.get(i),
              'strict_public_component':graphs['strict_public'][2].get(i),
              'length_m':r['geometry'].length,'excluded_reason':restriction(r)} for i,r in enumerate(roads)))
    return graphs, tree, joins, crossings, overlaps


def nearest(tree, indices, point, roads, comp):
    # Keep all exact ties. A nearest crossing can belong to several components.
    local = tree.query_nearest(point, all_matches=True)
    idx = sorted({indices[int(k)] for k in local}, key=lambda i:roads[i]['fid'])
    i = idx[0]
    g = roads[i]['geometry']
    snap = g.interpolate(g.project(point))
    return i, point.distance(snap), snap, sorted({comp[j] for j in idx}), idx


def qgis_audit(night_path, transform):
    rows=[]
    for p in sorted(ROOT.glob('*.qgz')):
        with zipfile.ZipFile(p) as z:
            root = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith('.qgs'))))
        for l in root.findall('.//projectlayers/maplayer'):
            if l.findtext('provider') != 'delimitedtext':
                continue
            uri=l.findtext('datasource') or ''
            parts=urlsplit(uri)
            params=parse_qs(parts.query)
            source=(p.parent/unquote(parts.path)).resolve()
            if '위도' not in params.get('yField',[]) or '경도' not in params.get('xField',[]):
                continue
            if source.exists():
                with source.open(encoding='utf-8-sig',newline='') as f:
                    records=list(csv.DictReader(f))
                raw_records={r['약국명']:r for r in csv.DictReader(night_path.open(encoding='utf-8-sig',newline=''))}
                for r in records:
                    a=raw_records.get(r['약국명'])
                    if a is None:
                        continue
                    x,y=transform.transform(float(r['경도']),float(r['위도']))
                    ax,ay=transform.transform(float(a['경도']),float(a['위도']))
                    rows.append({'project':p.name,'layer':l.findtext('layername'), 'name':r['약국명'],
                                 'provider':'delimitedtext','source':str(source),
                                 'source_crs':params.get('crs',[''])[0],
                                 'x_field':params.get('xField',[''])[0],'y_field':params.get('yField',[''])[0],
                                 'source_file_hash_equal_raw':sha(source)==sha(night_path),
                                 'x_5179':x,'y_5179':y,'difference_from_raw_m':math.hypot(x-ax,y-ay),
                                 'comparison_type':'QGIS CSV provider definition; not independent survey'})
            else:
                rows.append({'project':p.name,'source':str(source),'source_missing':True})
    write_csv('night_qgis_project_comparison.csv',rows)
    return rows


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    protected=sorted(set([p for p in RAW.rglob('*') if p.is_file()]+
                         [p for p in ROOT.iterdir() if p.is_file() and p.suffix.lower() in {'.qgz','.gpkg','.csv'}]))
    before={str(p.relative_to(ROOT)):sha(p) for p in protected}
    gpkg=RAW/'심야약국_연구지역.gpkg'
    roads=load_layer(gpkg,ROAD_LAYER)
    grids=load_layer(gpkg,GRID_LAYER)
    pharmacies=load_layer(gpkg,PHARM_LAYER)
    assert (len(roads),len(grids),len(pharmacies))==(5753,617,152)
    issues=[]
    for r in roads:
        g=r['geometry']
        if g is None or g.is_empty or g.geom_type!='LineString' or not g.is_valid or g.length<=EPS:
            issues.append({'fid':r['fid'],'issue':'invalid_empty_or_non_linestring'})
        elif not g.is_simple:
            issues.append({'fid':r['fid'],'issue':'self_intersection_not_automatically_split'})
    write_csv('road_geometry_issues.csv',issues,['fid','issue'])
    assert not any(r['issue']=='invalid_empty_or_non_linestring' for r in issues), 'Fix invalid geometry before topology'
    restricted=[{'fid':r['fid'],'osm_id':r.get('osm_id'),'name':r.get('name'),
                 'highway':r.get('highway'),'foot':r.get('foot'),'access':r.get('access'),
                 'bridge':r.get('bridge'),'tunnel':r.get('tunnel'),'layer':r.get('layer'),
                 'length_m':r['geometry'].length,'reason':restriction(r),'wkt':r['geometry'].wkt}
                for r in roads if restriction(r)]
    write_csv('restricted_roads_review.csv',restricted)
    tag_rows=[]
    for f in ['foot','access','bridge','tunnel','layer','level','oneway','oneway:foot','highway','sidewalk']:
        for value,n in Counter(txt(r.get(f)) or '(NULL)' for r in roads).items():
            tag_rows.append({'field':f,'value':value,'count':n,'field_exists':f in roads[0]})
    write_csv('road_tag_summary.csv',tag_rows)
    print('Building shared-vertex topology...',flush=True)
    graphs,all_tree,joins,crossings,overlaps=build_topology(roads)
    public_comp=graphs['public'][2]
    # Auto-link candidates limited to unexcluded surface edges; elevated edges
    # require a real stair/portal, so planar proximity alone cannot accept them.
    ground_idx=[i for i in public_comp if vertical(roads[i])[:3]==(0.0,False,False)
                and vertical(roads[i])[3] in ('','0')]
    ground_tree=STRtree([roads[i]['geometry'] for i in ground_idx])
    transform=Transformer.from_crs(4326,5179,always_xy=True)
    night_path=RAW/'수정구_공공심야약국_2026_좌표.csv'
    with night_path.open(encoding='utf-8-sig',newline='') as f:
        night_csv=list(csv.DictReader(f))
    assert len(night_csv)==4
    night=[]
    night_comparison=[]
    for k,r in enumerate(night_csv,1):
        lon,lat=float(r['경도']),float(r['위도'])
        global_ok=-180<=lon<=180 and -90<=lat<=90
        korea_ok=124<=lon<=132 and 33<=lat<=39
        assert global_ok and korea_ok
        x,y=transform.transform(lon,lat)
        nr={'fid':k,'name':r['약국명'],'address':r['주소'],'geometry':Point(x,y)}
        night.append(nr)
        matches=[p for p in pharmacies if p['name']==r['약국명']]
        assert len(matches)==1, 'Ambiguous night/day identity; review required'
        p=matches[0]
        night_comparison.append({'night_id':k,'name':r['약국명'],'address':r['주소'],
                                 'longitude':lon,'latitude':lat,'global_wgs84_range_ok':global_ok,
                                 'korea_range_ok':korea_ok,'x_5179':x,'y_5179':y,
                                 'day_fid':p['fid'],'day_code':p['code'],
                                 'day_x_5179':p['geometry'].x,'day_y_5179':p['geometry'].y,
                                 'difference_to_day_geometry_m':nr['geometry'].distance(p['geometry']),
                                 'within_10m':nr['geometry'].distance(p['geometry'])<=10,
                                 'exclude_from_new_designation_candidates':True})
    write_csv('night_coordinate_comparison.csv',night_comparison)
    qgis=qgis_audit(night_path,transform)
    dup_groups=defaultdict(list)
    for p in pharmacies:
        dup_groups[(p['geometry'].x,p['geometry'].y)].append(p)
    duplicate_rows=[]
    for group_no,(xy,members) in enumerate(((xy,ps) for xy,ps in dup_groups.items() if len(ps)>1),1):
        for p in members:
            ax,ay=transform.transform(p['x_wgs84'],p['y_wgs84'])
            duplicate_rows.append({'group_id':group_no,'group_size':len(members),'fid':p['fid'],
                                   'code':p['code'],'name':p['name'],'address':p['address'],
                                   'x_5179':xy[0],'y_5179':xy[1],'longitude':p['x_wgs84'],
                                   'latitude':p['y_wgs84'],'attribute_geometry_difference_m':math.hypot(ax-xy[0],ay-xy[1]),
                                   'different_address_count':len({m['address'] for m in members}),
                                   'review':'동일 건물·주소 정밀도·지오코딩 대표점 여부 확인; 삭제 금지'})
    write_csv('duplicate_pharmacy_coordinates_review.csv',duplicate_rows)
    night_codes={r['day_code'] for r in night_comparison}
    write_csv('pharmacy_analysis_membership.csv',({'fid':p['fid'],'code':p['code'],'name':p['name'],
               'address':p['address'],'in_day_set':True,'existing_public_night':p['code'] in night_codes,
               'eligible_new_designation_candidate_identity_only':p['code'] not in night_codes}
              for p in pharmacies))
    point_rows=[]
    for group,records in [('grid',grids),('day',pharmacies),('night',night)]:
        for p in records:
            point=p['geometry']
            ai,ad,ap,acs,ais=nearest(all_tree,list(range(len(roads))),point,roads,graphs['all'][2])
            i,d,snap,cs,idx=nearest(ground_tree,ground_idx,point,roads,public_comp)
            accepted=d<=MAX_CONNECT and len(cs)==1
            status='candidate_within_30m' if accepted else 'ambiguous_component_tie' if d<=MAX_CONNECT else 'review_30_to_100m' if d<=100 else 'far_over_100m'
            point_rows.append({'point_group':group,'point_id':p['fid'],'gid':p.get('gid',''),
                               'name':p.get('name',''),'address':p.get('address',''),
                               'x_5179':point.x,'y_5179':point.y,
                               'nearest_any_road_fid':roads[ai]['fid'],'nearest_any_distance_m':ad,
                               'nearest_any_restricted':bool(restriction(roads[ai])),
                               'nearest_any_vertical':str(vertical(roads[ai])),
                               'nearest_eligible_surface_road_fid':roads[i]['fid'],
                               'connect_distance_m':d,'snap_x_5179':snap.x,'snap_y_5179':snap.y,
                               'public_component_id':cs[0] if len(cs)==1 else '',
                               'tied_components':';'.join(map(str,cs)),
                               'tied_road_fids':';'.join(str(roads[j]['fid']) for j in idx),
                               'connection_candidate_accepted':accepted,'connection_status':status,
                               'real_connector_verified':False,'public_main_component':cs==[1],
                               'strict_public_components':';'.join(map(str,sorted({graphs['strict_public'][2][j] for j in idx}))),
                               '_components':cs})
    day_cs={c for p in point_rows if p['point_group']=='day' and p['connection_candidate_accepted'] for c in p['_components']}
    night_cs={c for p in point_rows if p['point_group']=='night' and p['connection_candidate_accepted'] for c in p['_components']}
    strict_destination_cs={group:{int(c) for p in point_rows if p['point_group']==group and p['connection_candidate_accepted']
                                  for c in p['strict_public_components'].split(';')} for group in ['day','night']}
    for p in point_rows:
        ok=p['connection_candidate_accepted']
        p['day_reachability']=('connected_component_exists' if set(p['_components']) & day_cs else 'no_day_in_component') if ok else 'unresolved_connector'
        p['night_reachability']=('connected_component_exists' if set(p['_components']) & night_cs else 'no_night_in_component') if ok else 'unresolved_connector'
        strict_cs={int(c) for c in p['strict_public_components'].split(';')}
        for destination in ['day','night']:
            p['strict_'+destination+'_reachability']=(
                'connected_component_exists' if strict_cs & strict_destination_cs[destination]
                else 'no_'+destination+'_in_component') if ok else 'unresolved_connector'
        p['reachability_basis']='component membership only; no shortest path'
        point=Point(p['x_5179'],p['y_5179'])
        nearby=[ground_idx[int(k)] for k in ground_tree.query(point,predicate='dwithin',distance=MAX_CONNECT)]
        p['alternative_day_component_within_30m']=any(public_comp[i] in day_cs for i in nearby)
        p['alternative_night_component_within_30m']=any(public_comp[i] in night_cs for i in nearby)
        del p['_components']
    write_csv('point_connections.csv',point_rows)
    write_csv('point_connection_failures.csv',[p for p in point_rows if not p['connection_candidate_accepted']],list(point_rows[0]))
    write_csv('points_reachability_review.csv',[p for p in point_rows if not p['connection_candidate_accepted'] or p['night_reachability']!='connected_component_exists' or not p['public_main_component']],list(point_rows[0]))
    no_dest=[p for p in point_rows if p['connection_candidate_accepted'] and
             (p['day_reachability']=='no_day_in_component' or p['night_reachability']=='no_night_in_component')]
    write_csv('points_no_destination_in_component.csv',no_dest,list(point_rows[0]))
    sensitivities=[]
    for threshold in [10,30,50,100]:
        for group in ['grid','day','night']:
            ps=[p for p in point_rows if p['point_group']==group]
            sensitivities.append({'threshold_m':threshold,'point_group':group,'total':len(ps),
                                  'accepted_candidates':sum(p['connect_distance_m']<=threshold and ';' not in p['tied_components'] for p in ps),
                                  'over_distance':sum(p['connect_distance_m']>threshold for p in ps),
                                  'ambiguous_within_distance':sum(p['connect_distance_m']<=threshold and ';' in p['tied_components'] for p in ps)})
    write_csv('connection_threshold_sensitivity.csv',sensitivities)
    # Endpoints near another line: diagnostic only, never close the gap here.
    gaps=[]
    public_graph=graphs['public'][0]
    for node,d in public_graph.nodes(data=True):
        if public_graph.degree(node)!=1:
            continue
        pt=Point(d['x'],d['y'])
        incident={e['road_index'] for _,_,e in public_graph.edges(node,data=True)}
        for k in ground_tree.query(pt,predicate='dwithin',distance=2.0):
            i=ground_idx[int(k)]
            if i in incident:
                continue
            dist=pt.distance(roads[i]['geometry'])
            # Include zero-distance endpoints on non-noded interiors.
            if any(public_comp[i]!=public_comp[j] for j in incident):
                gaps.append({'node_id':node,'x':pt.x,'y':pt.y,'incident_road_fids':';'.join(str(roads[j]['fid']) for j in incident),
                             'nearby_road_fid':roads[i]['fid'],'distance_m':dist,'reason':'separate_component_endpoint_near_line; manual review only'})
    write_csv('endpoint_gaps_within_2m_review.csv',gaps,['node_id','x','y','incident_road_fids','nearby_road_fid','distance_m','reason'])
    # Broad-source membership and clipping risk; do not add/delete pharmacies.
    broad=load_layer(RAW/'seongnam_pharmacies_202609.gpkg','seongnam_adjacent_pharmacies')
    broad_codes={p['code'] for p in broad}
    membership={'day_codes_unique':len({p['code'] for p in pharmacies}),
                'day_codes_not_in_broad_source':sum(p['code'] not in broad_codes for p in pharmacies),
                'night_unique_matches_in_day':len(night_codes),
                'new_candidate_identity_count':sum(p['code'] not in night_codes for p in pharmacies)}
    after={str(p.relative_to(ROOT)):sha(p) for p in protected}
    write_csv('source_integrity.csv',({'path':s,'sha256_before':h,'sha256_after':after[s],'unchanged':h==after[s]} for s,h in before.items()))
    assert before==after,'Source integrity mismatch'
    summary={'road_count':len(roads),'speed_m_s':SPEED,'crs':'EPSG:5179','connection_threshold_m':MAX_CONNECT,
             'graph':{label:{'nodes':g.number_of_nodes(),'edges':g.number_of_edges(),'components':len(cs),
                             'largest_component_nodes':len(cs[0]),'largest_component_roads':sum(c==1 for c in rc.values()),
                             'total_length_m':sum(d['length_m'] for *_,d in g.edges(data=True))}
                      for label,(g,cs,rc) in graphs.items()},
             'restricted_roads':len(restricted),'junction_decisions':dict(Counter(r['decision'] for r in joins)),
             'unconnected_intersection_records':len(crossings),'endpoint_gap_records':len(gaps),
             'overlapping_road_pairs':len(overlaps),
             'geometry_issue_records':len(issues),'duplicate_pharmacy_groups':len({r['group_id'] for r in duplicate_rows}),
             'duplicate_pharmacy_records':len(duplicate_rows),'membership':membership,
             'point_groups':{},'versions':{'python':platform.python_version(),'shapely':shapely.__version__,
              'pyproj':pyproj.__version__,'networkx':nx.__version__},'source_integrity_ok':before==after}
    for group in ['grid','day','night']:
        ps=[p for p in point_rows if p['point_group']==group]
        summary['point_groups'][group]={'count':len(ps),'connection_failures':sum(not p['connection_candidate_accepted'] for p in ps),
             'max_connection_distance_m':max(p['connect_distance_m'] for p in ps),
             'statuses':dict(Counter(p['connection_status'] for p in ps)),
             'day_reachability':dict(Counter(p['day_reachability'] for p in ps)),
             'night_reachability':dict(Counter(p['night_reachability'] for p in ps)),
             'strict_day_reachability':dict(Counter(p['strict_day_reachability'] for p in ps)),
             'strict_night_reachability':dict(Counter(p['strict_night_reachability'] for p in ps)),
             'not_main_component':sum(p['connection_candidate_accepted'] and not p['public_main_component'] for p in ps)}
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    make_report(summary,point_rows,night_comparison,qgis,sensitivities)
    print(json.dumps(summary,ensure_ascii=False,indent=2),flush=True)


def make_report(s,points,night,qgis,sensitivity):
    lines=['# 보행 네트워크 품질 검증 보고서','',
           '대상: 성남시 수정구 태평1~4동·복정동. EPSG:5179, 보행속도 0.7m/s.',
           '원본은 SQLite mode=ro로 읽었고 원본 파일 및 QGIS 프로젝트의 SHA-256 전후 일치를 확인했다. '
           '최단경로, Y_day, Y_night, gap, 최적 약국 선정은 수행하지 않았다. 도로 간 연결 구성요소와 점의 연결 후보만 검증했다.','',
           '## 1. 연결 방식과 해석 범위','',
           '- 원본 5,753개 LineString의 모든 기존 꼭짓점을 노드 후보로, 연속 꼭짓점 사이를 링크로 구성했다. 실제 링크 길이와 length/0.7의 비용을 저장했지만 최단경로에는 사용하지 않았다.',
           '- 서로 다른 도로는 **정확히 같은 기존 꼭짓점**을 공유하고 bridge/tunnel/layer가 호환될 때만 합쳤다. 수치 비교 EPS는 1e-7m이며, 가까운 좌표를 자동 이동하거나 틈을 메우지 않았다. 내부 선분끼리 단순히 교차하는 좌표는 자동 연결하지 않았다.',
           '- layer 누락은 일반 도로 0, bridge 활성 1, tunnel 활성 -1로 추정했다. tunnel=building_passage는 지상 통로로 취급했다. 명시적 level 값이 양쪽에 있고 다르면 합치지 않았다. 태그 누락이 실제 지상임을 증명하지는 않는다.',
           '- 교량/터널과 지상 도로가 **양쪽 끝점**을 공유하면 진입부라는 가정으로 잠정 연결했다. 교량-터널, 서로 다른 입체층 내부 교차는 연결하지 않았다. 이 가정은 junction_decisions.csv의 endpoint_portal_provisional로 전부 검토 가능하다. 이 연결마저 제외한 strict_public 민감도 네트워크도 별도로 산출했다.',
           '- foot 제한 또는 access=private/permit/residents/no/customers/delivery 도로는 공개 보행 검증망에서 제외했다. 제한 도로를 포함한 전체망도 비교용으로 계산했다. foot 명시 허용이 있더라도 access 제한은 보수적으로 검토·제외한다.',
           '- 자동차 oneway를 보행 일방통행으로 적용하지 않고 무방향 그래프를 구성했다. oneway:foot, 출입구·장벽·횡단보도·실제 고도 정보의 누락은 현장 검토 대상이다.',
           '- 도로별 OSM node ID가 없어 공유 좌표를 공유 노드의 대용으로 썼다. 따라서 이 결과는 명시한 규칙의 연결성이지 실제 통행 가능성을 확정한 결과가 아니다. 보수적 미연결과 태그 누락에 의한 오연결 가능성이 모두 남는다.','',
           '## 2. 네트워크 규모','',
           '| 네트워크 | 구성요소 | 노드 | 링크 | 최대 구성요소 노드 | 최대 구성요소 도로 피처 |',
           '|---|---:|---:|---:|---:|---:|']
    for k,g in s['graph'].items():
        lines.append(f"| {k} | {g['components']:,} | {g['nodes']:,} | {g['edges']:,} | {g['largest_component_nodes']:,} | {g['largest_component_roads']:,} |")
    lines += ['', 'all=제한 도로 포함, public=제한 도로 제외·끝점 진입부 잠정 허용, strict_public=제한 도로 및 층위 전환 끝점 연결 제외. 구성요소 번호는 각 망의 노드 수 내림차순이며 망 사이에서 같은 번호가 같은 구역을 뜻하지 않는다.',
              f"출입 제한 검토 도로 {s['restricted_roads']}개. 공유 꼭짓점 판단: `{json.dumps(s['junction_decisions'],ensure_ascii=False)}`.",
              f"자동 연결하지 않은 교차 기록 {s['unconnected_intersection_records']:,}건, 다른 구성요소의 끝점과 도로가 2m 이내인 검토 기록 {s['endpoint_gap_records']:,}건. 기록 수는 도로 쌍별 수이며 고유 장소 수가 아니다.",
              f"도형 검토 기록 {s['geometry_issue_records']}건(자기교차/비단순 선). 자기교차선은 내부 교차를 자동 분할하지 않으며 원래 선의 순서를 유지했다. 길이를 공유하는 도로 쌍 {s['overlapping_road_pairs']}건은 overlapping_roads_review.csv에 저장했다. 중복 선형인지 별도 층위인지 확인하기 전에는 병합하지 않았다.",'',
              '각 구성요소의 노드·링크·도로 피처 수, 길이, 범위는 components_*.csv에 전부 저장했다. 원본 도로별 소속은 road_components.csv로 추적할 수 있다.','',
              '## 3. 점에서 도로까지 연결거리','',
              'nearest_any_distance_m는 제한·입체 도로를 포함한 원본 전체 선까지의 최소 평면거리이다. 실제 연결 후보 connect_distance_m는 출입 제한을 제외한 지상 도로까지의 거리이다. 최근접 꼭짓점이 아니라 선분의 수직 투영점을 사용했다.',
              '허용거리 30m는 이 QA에서 정한 잠정 검토 기준이며 실측·법적 기준이 아니다. 30m 이내이고 최근접 동률 도로들의 구성요소가 하나일 때만 연결 후보로 분류한다. 30~100m는 검토, 100m 초과는 원거리 실패, 동률로 서로 다른 구성요소가 걸리면 모호한 연결 실패다. 입체 도로에 바로 붙이지 않는다.',
              '연결 후보도 실제 보행 연결 확인은 모두 False이다. 직선 연결이 건물·담장·수로·차도를 가로지르는지, 출입구가 있는지는 추가 자료가 필요하다. 실패점은 자동 정상 처리하지 않았다. 연결선을 그래프에 추가하거나 도로를 분할하지 않았고 투영점의 원래 도로 구성요소만 참조했다.','',
              '| 집합 | 전체 | 30m 기준 연결 실패·미확정 | 최대 연결거리(m) | 후보 중 최대 구성요소 밖 |',
              '|---|---:|---:|---:|---:|']
    for group,label in [('grid','격자 중심점'),('day','일반약국'),('night','공공심야약국')]:
        g=s['point_groups'][group]
        lines.append(f"| {label} | {g['count']} | {g['connection_failures']} | {g['max_connection_distance_m']:.2f} | {g['not_main_component']} |")
    lines += ['','연결 허용거리 민감도:','',
              '| 허용거리(m) | 집합 | 연결 후보 | 거리 초과 | 구성요소 동률 모호 |',
              '|---:|---|---:|---:|---:|']
    for r in sensitivity:
        lines.append(f"| {r['threshold_m']} | {r['point_group']} | {r['accepted_candidates']} | {r['over_distance']} | {r['ambiguous_within_distance']} |")
    lines += ['','실패점 전체는 point_connection_failures.csv, 모든 점의 거리·투영좌표·도로 fid·구성요소는 point_connections.csv에 있다.','',
              '## 4. 구성요소에 따른 도달 가능성','',
              '최단경로 계산 대신, 연결 후보가 있는 점과 약국이 같은 공개 보행 구성요소에 있는지만 비교했다. 이는 무방향·양의 길이 그래프에서 경로 존재 여부를 검사하는 방법이다. 연결 실패는 도달 불가로 단정하지 않고 unresolved_connector로 구분한다. 고립 구성요소가 있어도 약국과 같은 구성요소면 도달 가능하다.','',
              '| 집합 | 주간 약국과 같은 구성요소 | 주간 약국 없는 구성요소 | 심야약국과 같은 구성요소 | 심야약국 없는 구성요소 | 연결 미확정 |',
              '|---|---:|---:|---:|---:|---:|']
    for group in ['grid','day','night']:
        g=s['point_groups'][group];d=g['day_reachability'];n=g['night_reachability']
        lines.append(f"| {group} | {d.get('connected_component_exists',0)} | {d.get('no_day_in_component',0)} | {n.get('connected_component_exists',0)} | {n.get('no_night_in_component',0)} | {d.get('unresolved_connector',0)} |")
    lines += ['','주간 약국 자신도 주간 목적지 집합에 포함되므로 약국의 주간 도달 가능성에는 자기 자신이 포함된다. 이는 약국의 외부 연결성이나 다른 약국에 갈 수 있음을 증명하지 않는다. 최대 구성요소 밖 여부를 함께 확인해야 한다.',
              'alternative_*_component_within_30m은 30m 안의 어느 연결 후보에라도 목적지 구성요소가 있는지를 표시한다(현재 최근접 후보도 포함). 자동 재연결하지 않았으며 실제 접근 통로 검토용이다. 현재 후보 기준 도달 불가는 실제 세계에서의 절대적 도달 불가가 아니다.','',
              '진입부 잠정 연결을 제거한 strict_public의 경로 존재 민감도(동일한 최근접 도로·30m 기준):','',
              '| 집합 | 주간 목적지 구성요소 존재 | 주간 목적지 없음 | 심야 목적지 구성요소 존재 | 심야 목적지 없음 | 연결 미확정 |',
              '|---|---:|---:|---:|---:|---:|']
    for group in ['grid','day','night']:
        d=s['point_groups'][group]['strict_day_reachability'];n=s['point_groups'][group]['strict_night_reachability']
        lines.append(f"| {group} | {d.get('connected_component_exists',0)} | {d.get('no_day_in_component',0)} | {n.get('connected_component_exists',0)} | {n.get('no_night_in_component',0)} | {d.get('unresolved_connector',0)} |")
    lines += ['',
              '30m 이내이지만 주간·심야 목적지가 없는 격자 목록:','',
              '| gid | 구성요소 | 연결거리(m) | 30m 내 다른 목적지 구성요소 후보 |',
              '|---|---:|---:|---|']
    for p in points:
        if p['point_group']=='grid' and p['day_reachability']=='no_day_in_component':
            lines.append(f"| {p['gid']} | {p['public_component_id']} | {p['connect_distance_m']:.2f} | {p['alternative_day_component_within_30m']} |")
    lines += ['','최대 구성요소 밖의 연결 후보 약국:','',
              '| 집합 | 약국명 | 구성요소 | 연결거리(m) | 심야약국 구성요소와 연결 |',
              '|---|---|---:|---:|---|']
    for p in points:
        if p['point_group']!='grid' and p['connection_candidate_accepted'] and not p['public_main_component']:
            lines.append(f"| {p['point_group']} | {p['name']} | {p['public_component_id']} | {p['connect_distance_m']:.2f} | {p['night_reachability']} |")
    lines += ['','**더편한365모란약국은 주간 좌표와 심야 좌표 모두 구성요소 77에 연결되어 최대 구성요소와 분리된다.** 심야약국 자신을 포함하므로 심야 도달성 값은 True지만 일반 도로망과 통합되었다는 뜻은 아니다. 구성요소 24의 산성 온누리약국·약진보건약국·전주약국·행복한약국도 고립 검토 대상이며, 30m 내 다른 목적지 구성요소 후보가 있으므로 실제 출입구 연결 검토가 필요하다.','',
              '## 5. 약국 좌표 중복 및 심야약국 위치','',
              f"일반약국 152개는 {s['membership']['day_codes_unique']}개 고유 code를 가진다. 투영 좌표가 같은 {s['duplicate_pharmacy_groups']}개 그룹에 {s['duplicate_pharmacy_records']}개 약국이 들어 있다. 약국을 삭제하거나 병합하지 않았다. 약국명·주소·좌표는 duplicate_pharmacy_coordinates_review.csv에 저장했다. 서로 다른 주소가 같은 좌표인 사례는 동일 건물인지, 도로·동 대표점으로 지오코딩되었는지 확인해야 한다.",
              'CSV 위경도는 4개 모두 WGS84 전 세계 및 한국 범위에 들어간다. 경도=x, 위도=y(always_xy=True)로 EPSG:5179로 변환했다. 범위 검사는 측지 기준 자체를 증명하지 않지만 QGIS의 EPSG:4326 설정과 부합한다.','',
              '| 공공심야약국 | 변환 X | 변환 Y | 일반약국 동일명 도형과 거리(m) | 10m 이내 |',
              '|---|---:|---:|---:|---|']
    for r in night:
        lines.append(f"| {r['name']} | {r['x_5179']:.3f} | {r['y_5179']:.3f} | {r['difference_to_day_geometry_m']:.3f} | {r['within_10m']} |")
    qrows=[r for r in qgis if 'difference_from_raw_m' in r]
    lines += ['',f"QGIS 프로젝트 CSV 레이어 비교 {len(qrows)}건(약국×프로젝트). 최대 차이 {max((r['difference_from_raw_m'] for r in qrows),default=float('nan')):.6f}m. 각 QGIS 프로젝트에 저장된 CSV 경로·x/y 필드·CRS를 읽어 원본 CSV와 비교했다. 이 비교는 같은 CSV를 사용하는 설정의 일치 확인이며 독립적인 현장 위치 검증은 아니다. 일반약국의 별도 저장 도형과 비교한 거리와 구분해야 한다.",
              '**산성메디칼약국은 일반약국 도형과 10.249m 차이**가 있어 이 QA의 위치 대조 검토 기준 10m를 조금 넘는다. 일반약국 도형에서는 곰이약국·한사랑약국과 좌표가 같으므로 동일 건물인지 지오코딩 대표점 오류인지 우선 확인한다. 10m는 외부 표준이 아니라 위치 비교용 잠정 기준이다.','',
              '## 6. 분석 집합의 누락·중복 위험','',
              f"- 주간 집합 152개에 기존 공공심야약국 4개가 모두 포함되어 있다. 주간 집합에는 유지한다. 심야 CSV 4개를 다시 합쳐 156개로 세면 중복이다. 동일명과 주소를 확인하고 일반약국 code에 대응시켰다. 추가 지정 후보는 기존 심야약국 code 4개를 제외한 {s['membership']['new_candidate_identity_count']}개이며 이는 신원 기준 후보 수일 뿐, 위치·운영·연결성 검증을 통과한 최종 후보가 아니다.",
              f"- 주간 152개 중 인접 약국 원자료 1,215개에 code가 없는 것은 {s['membership']['day_codes_not_in_broad_source']}개이다. 다만 기존 1km 선정 경계가 네트워크 이동과 일치하지 않을 수 있어 경계 밖 유효 약국 누락 여부는 별도 검토해야 한다. 수정구 전체 148개와 분석용 152개를 혼용하지 않는다.",
              '- 중복 좌표는 중복 기관을 뜻하지 않는다. code를 유지하고 좌표 오류를 확인해야 한다. 서로 다른 약국이 한 대표점에 모이면 거리·후보 평가가 같아지는 편향이 생긴다.',
              '- 주간·심야약국의 지오코딩 출처가 달라 같은 약국도 위치가 조금 다르다. 서로 다른 도로 또는 구성요소에 붙는지 point_connections.csv를 함께 확인하고 향후 출입구 좌표를 통일해야 한다.',
              '- 약국 운영·폐업 여부, 심야 지정 유효기간·요일·휴일·실제 운영시간은 이번 위치 QA에서 검증하지 않았다. 이름만으로 장기 결합하지 말고 식별코드 매핑을 유지한다.',
              '- 인구통합 레이어의 총인구 NULL 387개, 고령인구 NULL 409개와 비공개/빈칸 의미는 앞선 검사의 미해결 사항이다. 접근시간 산정 이후 인구 가중 지표에 바로 0으로 대입하면 안 된다.','',
              '## 7. 판정 및 보완 순서','',
              '**현 단계 판정: 명시한 가정 아래 네트워크 연결성 QA는 재현 가능하지만 최종 접근시간·후보 최적화에 바로 확정 사용하기에는 보완이 필요하다.**',
              '1. restricted_roads_review.csv의 출입 제한을 현장·관리주체·OSM 원자료로 확인한다. 원본 태그를 임의 해제하지 않는다.',
              '2. endpoint_portal_provisional, 입체 교차 거절 지점, 2m 이내 끝점 틈을 검토하고 실제 OSM 공유 node ID·출입구·계단·횡단보도 자료를 보완한다. 보행속도 0.7m/s는 연결성에는 영향을 주지 않으며 계단·경사·신호 대기는 별도 비용 자료가 필요하다.',
              '3. 30m 초과·구성요소 동률 점과 최대 구성요소 밖 점을 우선 검토한다. 허용거리를 늘려 정상화하지 말고 실제 보행 연결선을 확보한다.',
              '4. 약국 중복 좌표의 정밀도와 공공심야약국 4개 신원 매핑을 확정한다. 기존 공공심야약국은 추가 지정 후보에서 제외하고 주간 집합에는 유지한다.',
              '5. 도로망 경계의 단절과 주변 약국 누락, 인구 결측 정책을 확인한 뒤 후속 접근시간 분석 여부를 판단한다.','',
              '## 8. 재현 방법과 산출물','',
              '프로젝트 루트에서 `.venv/Scripts/python.exe scripts/network_qa.py` 실행. 의존성은 scripts/network_qa_requirements.txt에 고정했다. 결과 폴더만 생성·갱신하며 원본을 쓰기 모드로 열지 않는다.',
              '이후 `.venv/Scripts/python.exe scripts/validate_network_qa.py`로 합성 교차로·교량·터널·층위·제한 도로·끝점 틈·투영점·동률 처리와 산출물 집계/무결성을 검증한다. 실행 결과는 validation_checks.csv에 저장한다.',
              '- components_all/public/strict_public.csv: 모든 구성요소 규모·범위',
              '- network_nodes_public.csv, network_edges_public.csv: 검증용 노드·링크 및 길이·비용·WKT',
              '- road_components.csv, road_tag_summary.csv, road_geometry_issues.csv: 도로별 추적 및 속성 검사',
              '- junction_decisions.csv, unconnected_intersections_review.csv, endpoint_gaps_within_2m_review.csv, overlapping_roads_review.csv: 연결 판단·미연결·겹침 검토',
              '- restricted_roads_review.csv: 출입 제한 도로 검토 목록',
              '- point_connections.csv, point_connection_failures.csv, points_reachability_review.csv, points_no_destination_in_component.csv: 모든 점·실패점·도달성 검토',
              '- connection_threshold_sensitivity.csv: 연결 허용거리 민감도',
              '- duplicate_pharmacy_coordinates_review.csv: 중복 좌표 약국명·주소·좌표',
              '- night_coordinate_comparison.csv, night_qgis_project_comparison.csv: 심야약국 변환 및 QGIS 위치 대조',
              '- pharmacy_analysis_membership.csv: 주간 포함·기존 심야 여부·추가 지정 신원 후보',
              '- source_integrity.csv, summary.json: 원본 무결성 및 수치 요약','',
              'CSV는 Excel에서 읽을 수 있도록 UTF-8 BOM으로 저장했다. 노드·링크 수는 도로 피처 수와 다르다. 구성요소별 도로 피처 수는 원본 도로 개수를 의미한다.']
    (OUT/'네트워크_품질검증_보고서.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')


if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    main()
