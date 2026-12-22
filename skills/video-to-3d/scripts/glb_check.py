#!/usr/bin/env python3
"""Check a self-contained product GLB, compare geometry, or replace already UV-aligned images."""
import argparse
from io import BytesIO
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image
import trimesh


def require(test, why):
    if not test:
        raise ValueError(why)


def unpack(raw):
    magic,version,n,j,tag=struct.unpack_from('<4sIII4s',raw)
    require((magic,version,n,tag)==(b'glTF',2,len(raw),b'JSON'),'Expected GLB 2')
    g=json.loads(raw[20:20+j])
    size,tag=struct.unpack_from('<I4s',raw,20+j)
    buf=raw[28+j:]
    require(tag==b'BIN\0' and size==len(buf),'Expected one binary chunk')
    require(len(g['buffers'])==1 and 'uri' not in g['buffers'][0],'Expected a single embedded buffer')
    require(all('uri' not in v and 'bufferView' in v for v in g.get('images',[])),'External texture')
    require(g.get('meshes') and not g.get('skins') and not g.get('animations'),'Expected static product mesh')
    for mesh in g['meshes']:
        for p in mesh['primitives']:
            require(p.get('mode',4)==4 and not p.get('targets'),'Expected static triangles')
    return g,buf


def view(g,b,i):
    v=g['bufferViews'][i]
    j=v.get('byteOffset',0)
    require(v['buffer']==0 and j>=0 and j+v['byteLength']<=len(b),'Invalid buffer view')
    return b[j:j+v['byteLength']]


def geometry(g,b):
    # Strict layout check, not equivalence under remeshing or node reordering.
    require(not set(g.get('extensionsUsed',[])).intersection({'KHR_draco_mesh_compression','EXT_meshopt_compression','EXT_mesh_gpu_instancing'}),
            'Use uncompressed geometry for strict comparisons')
    nodes=[{k:v for k,v in x.items() if k not in ('name','extras')} for x in g['nodes']]
    prims=[[(p['attributes'],p.get('indices')) for p in m['primitives']] for m in g['meshes']]
    fields=[]
    for a in g['accessors']:
        require('bufferView' in a and 'sparse' not in a,'Expected dense accessors')
        i=a['bufferView']
        v=g['bufferViews'][i]
        fields.append((a,v.get('byteStride'),view(g,b,i)))
    return g.get('scene',0),[x.get('nodes') for x in g.get('scenes',[])],nodes,prims,fields


def inspect(raw,omit):
    g,b=unpack(raw)
    images=[]
    for i,x in enumerate(g.get('images',[])):
        with Image.open(BytesIO(view(g,b,x['bufferView']))) as im:
            im.load()
            images.append(dict(index=i,name=x.get('name'),wh=im.size,format=im.format))
    scene=trimesh.load_scene(BytesIO(raw),file_type='glb',process=False)
    bodies=[]
    excluded=[]
    total=0
    for node in scene.graph.nodes_geometry:
        matrix,key=scene.graph[node]
        m=scene.geometry[key]
        require(len(m.faces) and np.isfinite(m.vertices).all() and np.isfinite(matrix).all(),'Invalid surface')
        require(m.faces.min()>=0 and m.faces.max()<len(m.vertices),'Bad triangle index')
        uv=getattr(m.visual,'uv',None)
        if uv is not None:
            require(len(uv)==len(m.vertices) and np.isfinite(uv).all(),'Invalid UV')
        part=trimesh.Trimesh(m.vertices,m.faces,process=False)
        part.apply_transform(matrix)
        total+=len(part.faces)
        name=getattr(getattr(m.visual,'material',None),'name','') or ''
        if any(token.casefold() in name.casefold() for token in omit):
            excluded.append(name)
        else:
            bodies.append(part)
    require(bodies,'No geometry in active scene')
    mesh=trimesh.util.concatenate(bodies)
    mesh.merge_vertices(digits_vertex=7)
    return dict(triangles=total,extents_xyz_m=scene.extents.round(7).tolist(),
                checked_triangles=len(mesh.faces),excluded_materials=excluded,
                zero_area_faces=int(np.count_nonzero(mesh.area_faces<=1.e-16)),
                closed_after_welding=bool(mesh.is_watertight),
                winding_consistent=bool(mesh.is_winding_consistent),images=images)


def replace(raw,changes):
    g,b=unpack(raw)
    before=geometry(g,b)
    changes_by_view={}
    for item in changes:
        idx,filename=item.split('=',1)
        idx=int(idx)
        require(0<=idx<len(g['images']),'Image index out of bounds')
        img=g['images'][idx]
        data=Path(filename).read_bytes()
        with Image.open(BytesIO(data)) as picture:
            picture.load()
            require(picture.format in ['PNG','JPEG'],'Use PNG or JPEG')
            mime=Image.MIME[picture.format]
        key=img['bufferView']
        require(key not in changes_by_view and sum(x['bufferView']==key for x in g['images'])==1,'Ambiguous replacement')
        changes_by_view[key]=data
        img.update(mimeType=mime,name=Path(filename).stem)
    buf=bytearray()
    for i,v in enumerate(g['bufferViews']):
        data=changes_by_view[i] if i in changes_by_view else view(g,b,i)
        buf.extend(bytes(-len(buf)%4))
        v['byteOffset']=len(buf)
        v['byteLength']=len(data)
        buf.extend(data)
    g['buffers'][0]['byteLength']=len(buf)
    buf.extend(bytes(-len(buf)%4))
    txt=json.dumps(g,separators=(',',':'),allow_nan=False).encode()
    txt+=b' '*(-len(txt)%4)
    content=struct.pack('<4sIII4s',b'glTF',2,28+len(txt)+len(buf),len(txt),b'JSON')+txt+struct.pack('<I4s',len(buf),b'BIN\0')+buf
    require(geometry(*unpack(content))==before,'Unexpected geometry change')
    return content


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('model',type=Path)
    ap.add_argument('--same-geometry',type=Path,help='Strict uncompressed layout/transform comparison against a reference GLB')
    ap.add_argument('--swap',action='append',metavar='INDEX=IMAGE',help='Replace an image in its existing UV layout. All materials using this image change.')
    ap.add_argument('--exclude-material',action='append',default=[],help='Ignore material names containing this string for shell diagnostics only')
    ap.add_argument('--out',type=Path,help='New working GLB after swapping textures')
    args=ap.parse_args()
    if bool(args.swap)!=bool(args.out):
        ap.error('Use --out together with --swap')
    raw=args.model.read_bytes()
    if args.swap:
        raw=replace(raw,args.swap)
    report=inspect(raw,args.exclude_material)
    if args.same_geometry:
        report['identical_geometry']=geometry(*unpack(raw))==geometry(*unpack(args.same_geometry.read_bytes()))
        require(report['identical_geometry'],'Geometry or layout differs from reference')
    if args.out:
        with args.out.open('xb') as out:
            out.write(raw)
        report['written']=str(args.out)
    print(json.dumps(report,indent=2,ensure_ascii=False))


if __name__=='__main__':
    main()
