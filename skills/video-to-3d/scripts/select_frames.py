#!/usr/bin/env python3
"""Pick an ordered sequence and disjoint check views. Requires FFmpeg, NumPy and OpenCV."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

import cv2 as cv
import numpy as np


def probe(src):
    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v', '-show_entries',
           'stream=width,height,codec_name,pix_fmt,color_transfer,color_space,color_primaries,avg_frame_rate,duration:stream_side_data=rotation:stream_tags=handler_name,title',
           '-of', 'json', str(src)]
    streams = json.loads(subprocess.check_output(cmd))['streams']
    if not streams:
        raise ValueError('No video stream')
    depth_tracks = [i for i,s in enumerate(streams) if any(
        word in str(s.get('tags', {})).lower() for word in ('depth','disparity','深度'))]
    if 0 in depth_tracks:
        raise ValueError('First video track appears to contain depth. Select the RGB stream first.')
    streams[0].pop('tags', None)
    if depth_tracks:
        streams[0]['depth_tracks'] = depth_tracks
    other = [i for i in range(1,len(streams)) if i not in depth_tracks]
    if other:
        streams[0]['other_video_tracks'] = other
    return streams[0]


def ffmpeg(src):
    return ['ffmpeg','-v','error','-nostdin','-i',str(src),'-map','0:v:0','-an','-sn']


def sharpness(src, roi):
    # Analyze the actual decoded order. Do not infer frame IDs from a nominal frame rate.
    cmd = ffmpeg(src)+['-vf','scale=320:320:flags=area','-fps_mode','passthrough',
                       '-f','rawvideo','-pix_fmt','gray','pipe:1']
    l,t,r,b = np.rint(np.array(roi)*320).astype(int)
    if not (0<=l<r<=320 and 0<=t<b<=320 and min(r-l,b-t)>=8):
        raise ValueError('Use normalized left top right bottom with at least 8 analysis pixels per side')
    values = []
    with subprocess.Popen(cmd,stdout=subprocess.PIPE) as p:
        while True:
            data=p.stdout.read(320*320)
            if not data:
                break
            if len(data)!=320*320:
                raise ValueError('Short frame')
            g=np.frombuffer(data,np.uint8).reshape(320,320)[t:b,l:r]
            values.append(float(cv.Laplacian(g,cv.CV_32F).var()))
        if p.wait():
            raise RuntimeError('Decode failed')
    return np.array(values)


def choose(values, views, reserve):
    n=len(values)
    if n<reserve+2 or views<2 or reserve<0:
        raise ValueError('Need at least two input images besides the nonnegative holdout count')
    count=min(n,views+reserve)
    ids=[]
    for block in np.array_split(np.arange(n),count):
        # Bias away from adjacent bin edges but keep the clearest nearby sample.
        distance=np.abs(block-block.mean())/len(block)
        ids.append(int(block[np.argmax(values[block]*(1-.35*distance))]))
    hold={ids[int((i+.5)*count/reserve)] for i in range(reserve)}
    return ids,hold


def tone(rgb, mode):
    """Static BT.2020 HDR to sRGB preview transform. No dynamic metadata."""
    u=np.arange(65536,dtype='f')/65535.
    if mode=='hlg':
        lut=np.where(u<=.5,u*u/3,(np.exp((u-.55991073)/.17883277)+.28466892)/12)*3.3
    else:
        v=u**(32/2523)
        lut=(np.maximum(v-3424/4096,0)/(2413/128-2392/128*v))**(16384/2610)*(10000/203)
    a=cv.transform(lut[rgb],np.float32([[1.66049,-.58764,-.07285],[-.12455,1.13290,-.00835],[-.01815,-.10058,1.11873]]))
    mx=np.maximum(a.max(2,keepdims=True),1.e-6)
    a*=np.where(mx<.64,1,(1-.36*np.exp((.64-mx)/.36))/mx)
    curve=np.clip(np.where(u<.0031308,12.92*u,1.055*u**(1/2.4)-.055)*255+.5,0,255).astype('uint8')
    return curve[np.clip(a*65535,0,65535).astype('uint16')]


def extract(src, out, ids, hold, scores, mode, roi):
    (out/'cache/input').mkdir(parents=True)
    (out/'holdout').mkdir()
    records=[]
    cols=min(8,len(ids))
    sheet=np.full((192*((len(ids)+cols-1)//cols),cols*192,3),35,np.uint8)
    closeup=np.full_like(sheet,35)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        # Write only the selected frames to temporary storage. FFmpeg autorotates on decode.
        selector='select='+'+'.join('eq(n\\,%d)'%i for i in ids)
        if mode!='sdr':
            selector+=',scale=in_color_matrix=bt2020:out_range=full:flags=accurate_rnd+full_chroma_int'
        cmd=ffmpeg(src)+['-vf',selector,'-fps_mode','passthrough','-pix_fmt',
                         'rgb24' if mode=='sdr' else 'rgb48be','-start_number','0',str(Path(tmp)/'%08d.png')]
        subprocess.run(cmd,check=True)
        files=sorted(Path(tmp).glob('*.png'))
        if len(files)!=len(ids):
            raise RuntimeError('Selected and decoded image counts disagree')
        for j,(idx,path) in enumerate(zip(ids,files)):
            role='holdout' if idx in hold else 'cache/input'
            dst=out/role/f'{idx:08d}.png'
            img=cv.imread(str(path),cv.IMREAD_UNCHANGED)
            if mode!='sdr':
                if img.dtype!=np.uint16:
                    raise RuntimeError('Expected high bit depth')
                img=tone(img[:,:,::-1],mode)[:,:,::-1]
                if not cv.imwrite(str(dst),img,[cv.IMWRITE_PNG_COMPRESSION,2]):
                    raise IOError(dst)
            else:
                path.rename(dst)
            h,w=img.shape[:2]
            records.append(dict(frame=idx,path=str(dst.relative_to(out)),holdout=idx in hold,
                                size_wh=[w,h],focus=round(float(scores[idx]),3)))
            x0,y0,x1,y1=np.rint(np.float32(roi)*[w,h,w,h]).astype(int)
            for board,tile in ((sheet,img),(closeup,img[y0:y1,x0:x1])):
                oh,ow=tile.shape[:2]
                if min(oh,ow)==0:
                    raise ValueError('Empty crop on decoded frame')
                s=164/max(oh,ow)
                view=cv.resize(tile,(max(1,round(ow*s)),max(1,round(oh*s))),interpolation=cv.INTER_AREA)
                y,x=divmod(j,cols)
                cell=board[y*192:(y+1)*192,x*192:(x+1)*192]
                oh,ow=view.shape[:2]
                l=(192-ow)//2;t=(166-oh)//2
                cell[t:t+oh,l:l+ow]=view
                cv.putText(cell,('%d'%idx)+('  CHECK' if idx in hold else ''),(9,184),cv.FONT_HERSHEY_SIMPLEX,.52,
                           (65,215,255) if idx in hold else (221,221,221),1,cv.LINE_AA)
    for name,board in [('contact.jpg',sheet),('roi.jpg',closeup)]:
        if not cv.imwrite(str(out/name),board):
            raise IOError('Cannot save contact sheet')
    return records


def main():
    if __package__:
        from .rgbd_input import movie_path, discover
    else:
        from rgbd_input import movie_path, discover
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('movie',type=Path,help='RGB video or recording folder with a single rgb/color video')
    a.add_argument('out',type=Path,help='new job directory')
    a.add_argument('--views',type=int,default=72,help='maximum number of construction views')
    a.add_argument('--holdout',type=int,default=5,help='extra check views')
    a.add_argument('--roi',nargs=4,type=float,default=[.15,.15,.85,.85],metavar=('LEFT','TOP','RIGHT','BOTTOM'))
    a.add_argument('--transfer',choices=['auto','sdr','hlg','pq'],default='auto')
    opt=a.parse_args()
    if opt.out.exists():
        a.error('Choose a new output directory')
    try:
        opt.movie=movie_path(opt.movie)
    except ValueError as exc:
        a.error(str(exc))
    meta=probe(opt.movie)
    tag=meta.get('color_transfer')
    mode=opt.transfer
    if mode=='auto':
        mode={'arib-std-b67':'hlg','smpte2084':'pq'}.get(tag,'sdr')
        if not tag or tag=='unknown':
            print('Untagged video, assuming SDR. Check the contact sheet.')
        if mode!='sdr' and meta.get('color_primaries','bt2020')!='bt2020':
            a.error('Check the HDR primaries. The built-in tone map assumes BT.2020.')
    scores=sharpness(opt.movie,opt.roi)
    ids,hold=choose(scores,opt.views,opt.holdout)
    opt.out.mkdir(parents=True,exist_ok=False)
    records=extract(opt.movie,opt.out,ids,hold,scores,mode,opt.roi)
    report=dict(source=opt.movie.name,stream=meta,decoded_frames=len(scores),zero_based=True,
                transfer_used=mode,roi_ltrb=opt.roi,holdout=sorted(hold),frames=records)
    depth=discover(opt.movie,report)
    if depth:
        report['rgbd']='rgbd.json'
        (opt.out/'rgbd.json').write_text(json.dumps(depth,indent=2,ensure_ascii=False,allow_nan=False)+'\n',encoding='utf-8')
        print('RGB-D:', depth['status'], depth.get('reason',''), opt.out/'rgbd.json')
    (opt.out/'frames.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    print(len(ids)-len(hold),'input,',len(hold),'check,',mode,opt.out/'contact.jpg')


if __name__=='__main__':
    main()
