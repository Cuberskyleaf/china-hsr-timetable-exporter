# -*- coding: utf-8 -*-
"""GeoPackage connection geometry; never a railway track alignment."""
import json
from datetime import date
from pydantic import Field
from .models import Record, Text
from .ingest import archive, now
from .od import dictionaries
from .exporters import write_table


class CityCoordinate(Record):
    city_adcode: str=Field(pattern=r"^\d{6}$")
    mapping_version: Text
    longitude: float=Field(ge=-180,le=180)
    latitude: float=Field(ge=-90,le=90)
    source: Text
    status: str=Field(pattern=r"^(VERIFIED|PROVISIONAL|CONFLICT)$")
    valid_from: date
    valid_to: date


def import_coordinates(store,workspace,path):
    raw=path.read_bytes();digest,saved=archive(raw,workspace)
    rows=[CityCoordinate.model_validate(r) for r in json.loads(raw)]
    with store.transaction():
        for r in rows:
            if r.valid_from>r.valid_to: raise ValueError("Reversed coordinate validity dates")
            values=list(r.model_dump().values())
            old=store.conn.execute("SELECT * FROM city_coordinates WHERE city_adcode=? AND mapping_version=?",values[:2]).fetchone()
            if old and old!=tuple([*values,digest]): raise ValueError("Coordinate version conflict")
            if not old: store.conn.execute("INSERT INTO city_coordinates VALUES (?,?,?,?,?,?,?,?,?)",[*values,digest])
        store.conn.execute("INSERT INTO reference_imports VALUES (?,?,?,?) ON CONFLICT DO NOTHING",[digest,"city_coordinates",str(saved.relative_to(workspace)),now()])
    return {"coordinates":len(rows)}


def export_gis(store,city_rows,output,mapping_version,day):
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import Point,LineString
    output.mkdir(parents=True,exist_ok=True)
    coords={r["city_adcode"]:r for r in dictionaries(store.conn.execute("SELECT * FROM city_coordinates WHERE mapping_version=? AND status='VERIFIED' AND valid_from<=? AND valid_to>=?",[mapping_version,day,day]))}
    nodes=sorted({r[k] for r in city_rows for k in ("origin_city","destination_city")})
    node_rows=[];issues=[]
    for node in nodes:
        c=coords.get(node)
        node_rows.append(dict(city_adcode=node,longitude=c["longitude"] if c else None,latitude=c["latitude"] if c else None,
                              coordinate_source=c["source"] if c else None, mapping_version=mapping_version))
        if c is None: issues.append({"entity":node,"reason":"Missing verified city coordinate for selected date/version"})
    edge_rows=[];geometries=[]
    for r in city_rows:
        row={k:v for k,v in r.items() if k not in ("service_ids",)}
        for key,value in row.items():
            if hasattr(value,"isoformat"): row[key]=value.isoformat()
        a,b=coords.get(r["origin_city"]),coords.get(r["destination_city"])
        row.update(origin_longitude=a["longitude"] if a else None,origin_latitude=a["latitude"] if a else None,
                   destination_longitude=b["longitude"] if b else None,destination_latitude=b["latitude"] if b else None,
                   geometry_meaning="STRAIGHT_CITY_CONNECTION_NOT_RAIL_TRACK")
        edge_rows.append(row)
        geometries.append(LineString([(a["longitude"],a["latitude"]),(b["longitude"],b["latitude"])]) if a and b else None)
    gpkg=output/"railway_connections.gpkg"
    point_rows=[r for r in node_rows if r["longitude"] is not None]
    point_frame=gpd.GeoDataFrame(pd.DataFrame(point_rows,columns=["city_adcode","longitude","latitude","coordinate_source","mapping_version"]),
        geometry=[Point(r["longitude"],r["latitude"]) for r in point_rows],crs="EPSG:4326")
    point_frame.to_file(gpkg,layer="city_nodes",driver="GPKG")
    valid=[(r,g) for r,g in zip(edge_rows,geometries) if g is not None]
    edge_frame=gpd.GeoDataFrame(pd.DataFrame([r for r,g in valid],columns=list(edge_rows[0]) if edge_rows else ["origin_city","destination_city","geometry_meaning"]),geometry=[g for r,g in valid],crs="EPSG:4326")
    edge_frame.to_file(gpkg,layer="city_connections",driver="GPKG")
    write_table(output/"city_nodes.csv",node_rows,["city_adcode","longitude","latitude"])
    write_table(output/"directed_edges.csv",edge_rows,["origin_city","destination_city","frequency"])
    result={"generated_at":now(),"mapping_version":mapping_version,"service_date":str(day),"crs":"EPSG:4326",
            "nodes":len(node_rows),"edges":len(edge_rows),"point_geometries":len(point_rows),"line_geometries":len(valid),
            "geometry_meaning":"Straight connections, NOT railway track alignments", "issues":issues}
    (output/"gis_manifest.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    return result
