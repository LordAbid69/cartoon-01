#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HARUN - 2D Bangladeshi school comedy | Remotion | 1080x1920 @ 60fps | single-file builder
-----------------------------------------------------------------------------------------
Install once (Node.js 18+ and FFmpeg must be on PATH):
    pip install numpy
Run:
    python make_harun.py              # full build + resumable render + audio mix + final mp4
    python make_harun.py --still 2400 # render one PNG frame (quick look) -> <dir>\\still_2400.png
    python make_harun.py --audio-only # only rebuild the SFX/music/voice mix
    python make_harun.py --fresh      # discard saved render chunks and start over
    python make_harun.py --dir "D:\\other\\folder"   (default below)
Everything (scene cuts, camera moves, SFX hits) comes from ONE timeline derived from Elevenlabs.mp3,
so picture and sound cannot drift. Rendered 5-second chunks are kept; re-run to resume.
"""
import os, sys, re, json, math, time, shutil, hashlib, argparse, subprocess, wave
try:
    import numpy as np
except ImportError:
    sys.exit("Missing numpy -> run:  pip install numpy")

DEFAULT_DIR = r"C:\Users\laptop villa\Documents\cnd"
AUDIO_NAME = "Elevenlabs.mp3"
FPS, CHUNK, SR = 60, 300, 44100
REF_DUR = 88.920813          # duration of the analysed narration; used to rescale if the file differs

# id, end-time(s) at the analysed narration, music mood, markers (fraction of scene), sfx [(fraction, name, gain, seconds)]
SCN = [
 ("intro",     2.30,"fun",  {},                                   [(0,"birds",.5,2.3),(.04,"pop",.7),(.3,"sparkle",.5)]),
 ("classone",  4.37,"fun",  {},                                   [(0,"bell",.6),(0,"murmur",.3,2.0),(.7,"pop",.5)]),
 ("wake",      7.20,"fun",  {"up":.58},                           [(0,"alarm",.5,1.65),(0,"birds",.3,2.8),(.58,"bonk",.7),(.6,"boing",.6),(.64,"yawn",.5)]),
 ("toilet",    8.60,"fun",  {"plop":.5},                          [(.1,"squeak",.4),(.5,"plop",.9),(.75,"sparkle",.4)]),
 ("walk",      9.91,"fun",  {},                                   [(0,"steps",.5,1.3),(0,"birds",.3,1.3),(.82,"horn",.5)]),
 ("late",     13.07,"tense",{"wake":.42,"clk":.72},               [(0,"snore",.5,1.35),(0,"alarm",.35,3.1),(.42,"sting",.8),(.43,"whoosh",.5),(.72,"drip",.5)]),
 ("rush",     15.25,"fun",  {"forget":.55,"out":.7,"pop":.85},    [(0,"steps",.6,1.4),(0,"whoosh",.6),(.2,"whoosh",.5),(.55,"pop",.7),(.7,"whoosh",.8),(.85,"pop",.7)]),
 ("street",   18.10,"fun",  {"stop":.62,"board":.8},              [(0,"steps",.7,1.8),(0,"whoosh",.4),(.6,"horn",.5),(.8,"whoosh",.6),(.84,"bonk",.5)]),
 ("bus",      19.89,"fun",  {"arrive":.82},                       [(0,"bus",.6,1.7),(.82,"brake",.5),(.9,"bell",.5)]),
 ("fine",     22.03,"fun",  {},                                   [(0,"birds",.4,2.0),(.1,"sparkle",.5),(.92,"gurgle",.5,.3)]),
 ("lunch",    25.90,"fun",  {"lit":.5},                           [(0,"murmur",.4,1.9),(.47,"bell",.6),(.5,"chalk",.5,1.8)]),
 ("urge",     27.77,"tense",{"hit":.12},                          [(.1,"gurgle",.9,1.6),(.12,"sting",.9),(.12,"thud",.8),(.5,"heart",.7,1.2)]),
 ("sweat",    29.20,"tense",{},                                   [(0,"heart",.8,1.4),(0,"gurgle",.3,1.4),(.2,"drip",.6),(.55,"drip",.5),(.8,"drip",.5)]),
 ("hold",     34.97,"tense",{"clench":.35,"squirm":.6},           [(0,"gurgle",.8,2.0),(.3,"creak",.4),(.35,"heart",.7,3.5),(.6,"creak",.5),(.7,"drip",.5),(.85,"squeak",.4)]),
 ("forbidden",38.77,"tense",{"bub":.45,"ban":.62},                [(.45,"pop",.7),(.62,"thud",.9),(.62,"sting",.45),(.8,"bonk",.4)]),
 ("cant",     42.53,"tense",{"home":.1,"cant":.62,"frz":.82},     [(.1,"pop",.6),(.1,"sparkle",.5),(.55,"heart",.6,.9),(.62,"crack",.9),(.63,"sting",.9),(.62,"gurgle",.8,.8)]),
 ("dash",     46.74,"fun",  {"go":.04,"corr":.16,"acc":.74},      [(.04,"whoosh",.8),(.06,"thud",.7),(.1,"bonk",.5),(.16,"steps",.8,2.4),(.16,"whoosh",.4),(.72,"scratch",.7),(.74,"splat",.95),(.76,"sting",.5)]),
 ("watery",   52.02,"sad",  {"water":.42,"pool":.6},              [(0,"flush",.6),(.42,"splash",.7),(.6,"drip",.5),(.7,"splat",.5),(.8,"drip",.4)]),
 ("corridor", 58.67,"tense",{},                                   [(0,"buzz",.5,6.6),(0,"drip",.4),(.3,"splat",.4),(.5,"drip",.5),(.7,"splat",.4)]),
 ("slip",     63.58,"tense",{"step":.35,"slip":.52,"land":.74},   [(.35,"squish",.8),(.52,"slide",.8),(.74,"thud",1.0),(.75,"bonk",.5),(.8,"drip",.3)]),
 ("covered",  67.94,"sad",  {"fly":.62},                          [(0,"buzz",.5,4.3),(.3,"drip",.5),(.5,"drip",.5)]),
 ("cleaner",  73.41,"fun",  {"wash":.35,"send":.62,"point":.78},  [(0,"steps",.5,1.0),(.1,"bonk",.5),(.35,"splash",.85),(.38,"sparkle",.6),(.62,"whoosh",.4),(.8,"bonk",.4)]),
 ("towelwalk",80.40,"sad",  {"laugh":.5,"zoom":.82},              [(0,"sadtb",.7),(0,"steps",.3,7.0),(.3,"laugh",.5,2.5),(.5,"laugh",.75,3.4)]),
 ("sink",     84.52,"sad",  {"oath":.24,"hole":.42,"gone":.86},   [(.42,"hole",.8,1.5),(.42,"rumble",.6,1.4),(.88,"pop",.8)]),
 ("nick",     88.92083,"fun",{"point":.3,"frz":.74,"fade":.93},   [(0,"laugh",.6,3.3),(.3,"bonk",.5),(.3,"sparkle",.5),(.74,"scratch",.8),(.74,"buzz",.3,1.0)]),
]

FILES = {}   # filled below (JS sources)
FILES["package.json"] = r'''{"name":"harun","version":"1.0.0","private":true,"dependencies":{}}'''
FILES["render.js"] = r'''
const {bundle}=require('@remotion/bundler');
const {renderMedia,renderStill,selectComposition}=require('@remotion/renderer');
const path=require('path'),fs=require('fs');
const log=o=>console.log(JSON.stringify(o));
(async()=>{
 const mode=process.argv[2];
 const tl=JSON.parse(fs.readFileSync(path.join('src','timeline.json')));
 const serveUrl=await bundle({entryPoint:path.resolve('src','index.jsx'),onProgress:p=>{if(p%25===0)log({ev:'bundle',p})}});
 const comp=await selectComposition({serveUrl,id:'Harun'});
 if(mode==='still'){await renderStill({composition:comp,serveUrl,frame:+process.argv[3],output:process.argv[4],imageFormat:'png'});log({ev:'all'});return;}
 const CH=+process.argv[3],conc=+process.argv[4]||null,dir=process.argv[5],total=tl.totalFrames,n=Math.ceil(total/CH);
 for(let i=0;i<n;i++){
  const a=i*CH,b=Math.min(total-1,a+CH-1),fin=path.join(dir,'chunk_'+String(i).padStart(4,'0')+'.mp4'),tmp=fin+'.part.mp4';
  if(fs.existsSync(fin)){log({ev:'skip',i,n,frames:b-a+1});continue;}
  if(fs.existsSync(tmp))fs.unlinkSync(tmp);
  let last=-10;
  await renderMedia({composition:comp,serveUrl,codec:'h264',outputLocation:tmp,frameRange:[a,b],crf:14,pixelFormat:'yuv420p',x264Preset:'medium',muted:true,concurrency:conc,imageFormat:'jpeg',jpegQuality:100,
   onProgress:p=>{if(p.renderedFrames-last>=6||p.renderedFrames===b-a+1){last=p.renderedFrames;log({ev:'prog',i,n,done:p.renderedFrames,enc:p.encodedFrames,total:b-a+1})}}});
  fs.renameSync(tmp,fin);log({ev:'done',i,n,frames:b-a+1});
 }
 log({ev:'all'});
})().catch(e=>{console.error(e);process.exit(1)});
'''
FILES["lib.jsx"] = r'''
import React,{createContext,useContext} from 'react';
import {useCurrentFrame,Freeze} from 'remotion';
export const C={navy:'#2b3a5c',navyD:'#1d2740',beige:'#e6d5b4',beigeL:'#f1e6cc',yel:'#f1d98a',brown:'#8d6b49',brownD:'#5a4230',off:'#f6f1e4',skin:'#c99770',ink:'#1c1a24',green:'#3d6a55',red:'#d8473b',gold:'#f4b400',poo:'#dcaa22',pooD:'#9c7410',blue:'#8fd3ff',pink:'#e58f98'};
export const clamp=(v,a=0,b=1)=>Math.min(b,Math.max(a,v));
export const lerp=(a,b,t)=>a+(b-a)*t;
export const eo=t=>1-Math.pow(1-clamp(t),3);
export const eio=t=>{t=clamp(t);return t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2};
export const back=t=>{t=clamp(t);return 1+2.70158*Math.pow(t-1,3)+1.70158*Math.pow(t-1,2)};
export const kf=(t,pts,ease=eio)=>{if(t<=pts[0][0])return pts[0][1];for(let i=1;i<pts.length;i++){if(t<=pts[i][0]){const[a,u]=pts[i-1],[b,v]=pts[i];return lerp(u,v,ease((t-a)/(b-a)))}}return pts[pts.length-1][1]};
export const rnd=n=>{const s=Math.sin(n*127.1+311.7)*43758.5453;return s-Math.floor(s)};
export const jit=(f,a,s=0)=>(rnd(f*1.7+s)-.5)*2*a;
export const mix=(a,b,t)=>{const q=c=>[1,3,5].map(i=>parseInt(c.slice(i,i+2),16));const A=q(a),B=q(b);return '#'+A.map((v,i)=>Math.round(v+(B[i]-v)*clamp(t)).toString(16).padStart(2,'0')).join('')};
export const ScCtx=createContext(null);
export const useSc=()=>{const sc=useContext(ScCtx),f=useCurrentFrame();return{f,t:f/60,p:f/Math.max(1,sc.frames-1),d:sc.frames/60,frames:sc.frames,ev:sc.ev,sc}};
export const foc=(cx,cy,s)=>[s,-s*(cx-540),-s*(cy-960)];
const camAt=(p,k)=>k?[1,2,3].map(j=>kf(p,k.map(a=>[a[0],a[j]]))):[1,0,0];
export const Frz=({at,children})=>{const {f}=useSc();return f>=at?<Freeze frame={at}>{children}</Freeze>:children};
const Defs=()=>{const sp=[];for(let i=0;i<60;i++)sp.push(<circle key={i} cx={rnd(i)*180} cy={rnd(i+99)*180} r={.6+rnd(i+7)*1.7} fill="#5a4230" opacity={.1+rnd(i+3)*.25}/>);
return <defs><pattern id="grain" width="180" height="180" patternUnits="userSpaceOnUse">{sp}</pattern>
<radialGradient id="vig" cx="50%" cy="50%" r="78%"><stop offset="55%" stopColor="#1d2740" stopOpacity="0"/><stop offset="100%" stopColor="#1d2740" stopOpacity=".75"/></radialGradient>
<linearGradient id="skyg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#b9d2d6"/><stop offset="1" stopColor="#f7ebc6"/></linearGradient>
<linearGradient id="beam" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#fff3b0" stopOpacity=".5"/><stop offset="1" stopColor="#fff3b0" stopOpacity="0"/></linearGradient>
<radialGradient id="spot" cx="50%" cy="62%" r="55%"><stop offset="35%" stopColor="#10162a" stopOpacity="0"/><stop offset="100%" stopColor="#10162a" stopOpacity=".85"/></radialGradient><clipPath id="eyeclip"><ellipse rx="25" ry="29"/></clipPath></defs>};
export const Stage=({children,cam,shake=0,dark=0,tint,flash=0,filter,post})=>{const {f,p}=useSc();const[s,x,y]=camAt(p,cam);
return <svg width="1080" height="1920" viewBox="0 0 1080 1920" style={{display:'block',filter}}><Defs/>
<g transform={`translate(${540+x+(shake?jit(f,shake):0)} ${960+y+(shake?jit(f,shake,9):0)}) scale(${s}) translate(-540 -960)`}>{children}</g>
{tint&&<rect width="1080" height="1920" fill={tint[0]} opacity={tint[1]}/>}
<rect width="1080" height="1920" fill="url(#grain)" opacity=".55"/>
<rect width="1080" height="1920" fill="url(#vig)" opacity={clamp(.6+dark,0,1)}/>
{post}{flash>0&&<rect width="1080" height="1920" fill="#fff" opacity={flash}/>}</svg>};
'''
FILES["fx.jsx"] = r'''
import React from 'react';
import {C,clamp,back,eo,rnd,useSc} from './lib';
const O={stroke:C.ink,strokeWidth:4,strokeLinejoin:'round',strokeLinecap:'round'};
export const Sweat=({x=0,y=0,n=3,sp=1.2,s=1,spread=55,drop=90})=>{const{f}=useSc();return <g transform={`translate(${x} ${y}) scale(${s})`}>{Array.from({length:n},(_,i)=>{const ph=((f*sp*.6+i*(60/n))%60)/60;return <path key={i} transform={`translate(${(rnd(i*3+1)-.5)*2*spread} ${ph*drop}) scale(${Math.min(1,ph*6)*(1-ph*.3)})`} opacity={1-ph*ph} d="M0 -22 Q15 2 0 14 Q-15 2 0 -22Z" fill={C.blue} {...O} strokeWidth="3.5"/>})}</g>};
export const Burst=({cx,cy,n=24,r0=260,r1=1000,w=10,col='#fff',op=.55,k=3})=>{const{f}=useSc();const sd=Math.floor(f/k);return <g opacity={op}>{Array.from({length:n},(_,i)=>{const a=(i/n)*6.283+rnd(sd+i)*.25,l0=r0+rnd(sd*3+i)*90,l1=r1-rnd(sd+i*5)*250;return <line key={i} x1={cx+Math.cos(a)*l0} y1={cy+Math.sin(a)*l0} x2={cx+Math.cos(a)*l1} y2={cy+Math.sin(a)*l1} stroke={col} strokeWidth={w*(.5+rnd(i))} strokeLinecap="round"/>})}</g>};
export const Speed=({n=14,dir=1,col='#fff',op=.5,y0=300,y1=1700,sp=60,len=260})=>{const{f}=useSc();return <g opacity={op}>{Array.from({length:n},(_,i)=>{const y=y0+rnd(i)*(y1-y0),x=(((f*sp*dir+i*229)%1500)+1500)%1500-210;return <rect key={i} x={x} y={y} width={len*(.5+rnd(i+3))} height={6+rnd(i+8)*8} rx="5" fill={col}/>})}</g>};
export const Star=({x,y,r=140,t=1,rot=0,col=C.gold,n=11})=>{if(t<=0)return null;const sc=back(t);const pts=Array.from({length:n*2},(_,i)=>{const a=(i/(n*2))*6.283,R=i%2?r*.55:r*(.9+rnd(i)*.2);return`${Math.cos(a)*R},${Math.sin(a)*R}`}).join(' ');return <g transform={`translate(${x} ${y}) rotate(${rot}) scale(${sc})`}><polygon points={pts} fill={col} {...O} strokeWidth="6"/><polygon points={pts} fill="#fff" opacity=".45" transform="scale(.55)"/></g>};
export const Bubble=({x,y,w=430,h=330,t=1,tail=[-130,250],children})=>{if(t<=0)return null;const sc=back(t);const cs=Array.from({length:12},(_,i)=>{const a=i/12*6.283;return[Math.cos(a)*w*.42,Math.sin(a)*h*.4,h*.24+rnd(i)*12]});const tl=[[.25,22],[.55,15],[.85,10]].map(([k,r])=>[tail[0]*k+ -20,tail[1]*k,r]);
const all=[...cs,[0,0,h*.4],...tl];return <g transform={`translate(${x} ${y}) scale(${sc})`}>{all.map((c,i)=><circle key={i} cx={c[0]} cy={c[1]} r={c[2]} fill="#fff" stroke={C.ink} strokeWidth="6"/>)}{all.map((c,i)=><circle key={'b'+i} cx={c[0]} cy={c[1]} r={c[2]-3} fill="#fffdf4"/>)}{children}</g>};
export const Stink=({x,y,n=3,s=1,col='#7fa84a'})=>{const{f}=useSc();return <g transform={`translate(${x} ${y}) scale(${s})`}>{Array.from({length:n},(_,i)=>{const ph=((f*.8+i*30)%90)/90;return <path key={i} transform={`translate(${(i-(n-1)/2)*46} ${-ph*110})`} opacity={Math.sin(ph*3.14)*.9} d="M0 0 q16 -26 0 -52 q-16 -26 0 -52" fill="none" stroke={col} strokeWidth="9" strokeLinecap="round"/>})}</g>};
export const Puddle=({x,y,w=300,t=1,col=C.poo})=>{if(t<=0)return null;const rx=w/2*eo(t),ry=w*.085*eo(t);return <g><ellipse cx={x} cy={y} rx={rx} ry={ry} fill={col} stroke={C.pooD} strokeWidth="5"/><ellipse cx={x-rx*.25} cy={y-ry*.25} rx={rx*.4} ry={ry*.3} fill="#fff" opacity=".35"/><circle cx={x+rx*.5} cy={y} r={ry*.28} fill="#fff" opacity=".3"/></g>};
export const Fly=({cx,cy,r=60,sd=0,s=1})=>{const{f}=useSc();const a=f*.13*(1+rnd(sd)*.5)+sd*2,x=cx+Math.cos(a)*r+Math.sin(f*.9+sd)*8,y=cy+Math.sin(a*1.3)*r*.6+Math.cos(f*1.1+sd)*8,fl=Math.sin(f*2.2)*.5+.5;return <g transform={`translate(${x} ${y}) scale(${s})`}><ellipse cx="-6" cy="-9" rx="9" ry={4+fl*5} fill="#fff" stroke={C.ink} strokeWidth="2" opacity=".85"/><ellipse cx="7" cy="-9" rx="9" ry={4+fl*5} fill="#fff" stroke={C.ink} strokeWidth="2" opacity=".85"/><ellipse rx="11" ry="8" fill={C.ink}/></g>};
export const Zzz=({x,y,s=1})=>{const{f}=useSc();return <g transform={`translate(${x} ${y}) scale(${s})`}>{[0,1,2].map(i=>{const ph=((f*.7+i*30)%90)/90;return <text key={i} x={ph*60+i*14} y={-ph*150} fontSize={50+i*18} fontWeight="900" fontFamily="Arial Black,Arial" fill="#fff" stroke={C.ink} strokeWidth="5" paintOrder="stroke" opacity={Math.sin(ph*3.14)}>Z</text>})}</g>};
export const Spark=({x,y,r=30,ph=0})=>{const{f}=useSc();const k=Math.abs(Math.sin((f+ph)*.07));return <path transform={`translate(${x} ${y}) rotate(${(f+ph)*.8}) scale(${k})`} d={`M0 ${-r} Q4 -4 ${r} 0 Q4 4 0 ${r} Q-4 4 ${-r} 0 Q-4 -4 0 ${-r}Z`} fill="#fff7c2" stroke="#e5b800" strokeWidth="3"/>};
export const Ring=({x,y,t0=0,n=3,gap=8,col='#fff',max=420,w=10,loop=0})=>{const{f}=useSc();return <g>{Array.from({length:n},(_,i)=>{let q=(f-t0-i*gap)/40;if(loop)q=(((q*40)%loop)+loop)%loop/loop;if(q<0||q>1)return null;return <circle key={i} cx={x} cy={y} r={20+q*max} fill="none" stroke={col} strokeWidth={w*(1-q)} opacity={1-q}/>})}</g>};
export const Puff=({x,y,t0=0,r=80,n=6,col='#efe6cf'})=>{const{f}=useSc();const q=(f-t0)/36;if(q<0||q>1)return null;return <g opacity={1-q}>{Array.from({length:n},(_,i)=>{const a=i/n*6.283;return <circle key={i} cx={x+Math.cos(a)*r*q*1.3} cy={y+Math.sin(a)*r*q*.6-q*30} r={r*.45*(.5+q)} fill={col} stroke="#a89a7c" strokeWidth="4"/>})}</g>};
export const Marks=({x,y,r=120,t=1,col=C.ink})=>t<=0?null:<g stroke={col} strokeWidth="9" strokeLinecap="round" transform={`translate(${x} ${y}) scale(${back(t)})`}>{[-50,-20,10,40].map(a=><line key={a} x1={Math.cos((a-90)*.01745)*r} y1={Math.sin((a-90)*.01745)*r} x2={Math.cos((a-90)*.01745)*(r+44)} y2={Math.sin((a-90)*.01745)*(r+44)}/>)}</g>;
export const Gurgle=({x,y,s=1,n=3})=>{const{f}=useSc();return <g transform={`translate(${x} ${y}) scale(${s})`} fill="none" stroke="#8a4b2a" strokeWidth="7" strokeLinecap="round">{Array.from({length:n},(_,i)=><path key={i} transform={`translate(${(i-(n-1)/2)*60} ${Math.sin(f*.5+i*2)*6})`} d="M0 0 q14 -18 0 -36 q-14 -18 0 -36" opacity=".8"/>)}</g>};
export const Drops=({x,y,t0=0,n=7,sp=14,col=C.blue})=>{const{f}=useSc();const q=(f-t0)/30;if(q<0||q>1)return null;return <g>{Array.from({length:n},(_,i)=>{const a=-3.14+i/(n-1)*3.14;return <circle key={i} cx={x+Math.cos(a)*q*sp*20} cy={y+Math.sin(a)*q*sp*14+q*q*160} r={13*(1-q*.5)} fill={col} stroke={C.ink} strokeWidth="3" opacity={1-q*q}/>})}</g>};
'''
FILES["person.jsx"] = r'''
import React from 'react';
import {C,clamp,useSc} from './lib';
import {Sweat} from './fx';
const OL={stroke:C.ink,strokeWidth:5,strokeLinejoin:'round',strokeLinecap:'round'};
const MD={happy:{b:[-4,-5],m:'smile'},sleepy:{lid:.6,b:[0,4],m:'flat'},worry:{e:1.08,b:[18,-8],m:'wavy'},panic:{e:1.28,pu:.55,b:[20,-20],m:'wail'},shock:{e:1.35,pu:.45,b:[-4,-26],m:'o'},strain:{e:.9,lid:.4,b:[-24,6],m:'grit'},defeat:{lid:.5,pd:9,b:[22,2],m:'frown'},awkward:{b:[14,-6],m:'smirk',pu:.9},laugh:{shut:1,b:[-6,-12],m:'laugh'},angry:{lid:.3,b:[-26,2],m:'grit'},cry:{lid:.3,b:[24,0],m:'wail',tears:1},content:{shut:1,b:[-6,-4],m:'smile'},grin:{b:[-8,-10],m:'grin'}};
const D='#6b1f2a';
const Mouth=({m})=>{switch(m){
case'smile':return <path d="M-28 -6 Q0 24 28 -6" fill="none" {...OL}/>;
case'grin':return <path d="M-32 -8 Q0 38 32 -8Z" fill={D} {...OL}/>;
case'o':return <ellipse rx="13" ry="18" fill={D} {...OL}/>;
case'flat':return <path d="M-18 4 L18 4" {...OL}/>;
case'grit':return <g><rect x="-30" y="-10" width="60" height="22" rx="8" fill="#fff" {...OL}/><path d="M-15 -10V12M0 -10V12M15 -10V12" {...OL} strokeWidth="3"/></g>;
case'wail':return <g><path d="M-34 -10 Q0 -26 34 -10 Q30 44 0 46 Q-30 44 -34 -10Z" fill={D} {...OL}/><ellipse cy="32" rx="16" ry="9" fill="#d96b7a"/></g>;
case'frown':return <path d="M-24 14 Q0 -8 24 14" fill="none" {...OL}/>;
case'wavy':return <path d="M-26 4 Q-13 -8 0 4 T26 4" fill="none" {...OL}/>;
case'smirk':return <path d="M-24 6 Q6 14 28 -8" fill="none" {...OL}/>;
case'laugh':return <g><path d="M-36 -10 Q0 56 36 -10Z" fill={D} {...OL}/><path d="M-20 14 Q0 30 20 14 Q0 8 -20 14Z" fill="#d96b7a"/></g>;
default:return null}};
const HAIR={messy:'M-86 -240 Q-96 -300 -62 -322 L-72 -352 L-42 -334 L-32 -364 L-8 -336 L10 -368 L26 -336 L52 -358 L58 -326 L86 -340 L80 -300 Q96 -280 86 -240 Q62 -282 30 -268 Q0 -292 -30 -268 Q-62 -282 -86 -240Z',
short:'M-88 -240 Q-96 -322 0 -332 Q96 -322 88 -240 Q70 -284 0 -288 Q-70 -284 -88 -240Z'};
const ST=[[-22,-132,22],[24,-118,20],[0,-104,24],[-36,-152,13],[34,-150,12],[8,-146,14],[-10,-166,11]];
export const Person=({x=0,y=1450,s=1.6,flip=false,hair='messy',hc=C.ink,skin=C.skin,top=C.off,bot=C.navy,outfit='uniform',bag=true,mood='happy',look=[0,0],mouth,mess=0,sweat=0,bob=0,ph=0,lamp=0,bend=0,aamp=0,elbow=0,lean=0,sit=false,arms,legs,tilt=0,sq=1,htilt=0,hy=0,glasses=false,stache=false,cheeks=false,op=1,seed=0,shadow=true,eyes})=>{
const{f}=useSc();const md=MD[mood]||MD.happy;
const bl=clamp(1-Math.abs(((f+seed*47)%170)-4)/4),idle=Math.sin(f/22+seed)*2.5,sy=sit?48:0;
const leg=k=>{if(legs&&legs[k])return legs[k];if(sit)return[-90,90];const q=ph+(k==='l'?Math.PI:0);return[-lamp*Math.sin(q),bend*Math.max(0,Math.cos(q))]};
const arm=k=>{if(arms&&arms[k])return arms[k];const sg=k==='r'?1:-1,q=ph+(k==='r'?0:Math.PI);return[sg*-8-sg*aamp*Math.sin(q),-sg*elbow]};
const bc=outfit==='towel'?skin:bot,sc=outfit==='towel'||outfit==='saree'?(outfit==='saree'?top:skin):top;
const Leg=({k,x})=>{const[a,b]=leg(k);return <g transform={`translate(${x} -92) rotate(${a})`}><rect x="-17" y="-4" width="34" height="56" rx="15" fill={bc} {...OL}/>{mess>.15&&<ellipse cx="2" cy="22" rx="14" ry="18" fill={C.poo} stroke={C.pooD} strokeWidth="3"/>}<g transform={`translate(0 46) rotate(${b})`}><rect x="-15" y="-2" width="30" height="36" rx="12" fill={bc} {...OL}/>{mess>.35&&<ellipse cy="12" rx="13" ry="10" fill={C.poo} stroke={C.pooD} strokeWidth="3"/>}<path d="M-16 26 L15 26 L15 33 Q36 35 36 41 Q36 44 30 44 L-16 44Z" fill={C.ink} {...OL}/><path d="M-14 41 H30" stroke="#6a6a78" strokeWidth="3"/></g></g>};
const Arm=({k})=>{const[a,b]=arm(k);return <g transform={`translate(${k==='r'?52:-52} -158) rotate(${a})`}><rect x="-14" y="-6" width="28" height="48" rx="13" fill={sc} {...OL}/><g transform={`translate(0 40) rotate(${b})`}><rect x="-11" y="-4" width="22" height="42" rx="10" fill={skin} {...OL}/><circle cy="44" r="14" fill={skin} {...OL}/>{mess>.3&&<ellipse cy="18" rx="10" ry="8" fill={C.poo} stroke={C.pooD} strokeWidth="2"/>}</g></g>};
const lid=Math.max(md.lid||0,bl),e=md.e||1,pu=md.pu||1,lk=eyes||look;
const eye=sg=><g key={sg} transform={`translate(${sg*31} -243) scale(${e})`}>{md.shut?<path d="M-22 4 Q0 -22 22 4" fill="none" {...OL} strokeWidth="6"/>:<><ellipse rx="25" ry="29" fill="#fff" {...OL}/><g clipPath="url(#eyeclip)"><circle cx={lk[0]*9} cy={lk[1]*10+(md.pd||0)} r={11.5*pu} fill={C.ink}/><circle cx={lk[0]*9-4} cy={lk[1]*10+(md.pd||0)-5} r="3.8" fill="#fff"/><rect x="-30" y="-34" width="60" height={Math.max(0,68*lid)} fill={skin}/>{lid>.05&&<path d={`M-28 ${-34+68*lid} L28 ${-34+68*lid}`} {...OL} strokeWidth="4"/>}</g></>}</g>;
const brow=sg=><path key={sg} d="M-20 0 L20 0" transform={`translate(${sg*32} ${-286+md.b[1]}) rotate(${sg*md.b[0]})`} {...OL} strokeWidth="8"/>;
return <g transform={`translate(${x} ${y}) scale(${flip?-s:s} ${s*sq}) rotate(${tilt})`} opacity={op}>
{shadow&&<ellipse cy="4" rx="78" ry="12" fill="#1d2740" opacity=".22"/>}
<g transform={`translate(0 ${sy+bob})`}>
{outfit!=='saree'&&<><Leg k="l" x={-20}/><Leg k="r" x={20}/></>}
{outfit==='saree'&&<><ellipse cx="-22" cy="-4" rx="22" ry="10" fill={C.ink}/><ellipse cx="26" cy="-4" rx="22" ry="10" fill={C.ink}/></>}
<g transform={`rotate(${lean} 0 -92)`}>
{bag&&<rect x="-72" y="-182" width="144" height="108" rx="26" fill="#b6503c" {...OL}/>}
{outfit==='saree'?<g><path d="M-54 -172 Q0 -184 54 -172 L86 -10 Q0 8 -86 -10Z" fill="#9b3d4a" {...OL}/><path d="M-54 -172 L54 -96 L54 -66 L-54 -142Z" fill="#e7b64c" stroke={C.ink} strokeWidth="4"/><path d="M-30 -100 L-40 -14M0 -90 L0 -8M30 -100 L40 -14" stroke="#6e2430" strokeWidth="4"/></g>
:outfit==='towel'?<g><path d="M-60 -170 L60 -170 L68 -46 L-68 -46Z" fill="#f2ead6" {...OL}/>{[-134,-100,-66].map(v=><path key={v} d={`M-63 ${v} H63`} stroke={C.red} strokeWidth="9"/>)}<circle cx="18" cy="-156" r="11" fill="#e6dcc2" {...OL} strokeWidth="4"/></g>
:<g><rect x="-58" y="-104" width="116" height="22" rx="8" fill={bot} {...OL}/><path d="M-52 -172 Q0 -184 52 -172 L58 -90 L-58 -90Z" fill={top} {...OL}/><path d="M-20 -178 L0 -154 L20 -178" fill="#fff" {...OL} strokeWidth="4"/>{outfit==='uniform'&&<path d="M-7 -158 L7 -158 L11 -112 L0 -102 L-11 -112Z" fill={C.navy} {...OL} strokeWidth="4"/>}<rect x="22" y="-146" width="22" height="24" rx="4" fill="none" stroke="#b9ae93" strokeWidth="3"/>{bag&&<path d="M-34 -172 Q-44 -130 -34 -92 M34 -172 Q44 -130 34 -92" fill="none" stroke="#7f3426" strokeWidth="10"/>}</g>}
{ST.slice(0,Math.ceil(mess*7)).map((q,i)=><g key={i}><ellipse cx={q[0]} cy={q[1]} rx={q[2]} ry={q[2]*.8} fill={C.poo} stroke={C.pooD} strokeWidth="3"/>{mess>.6&&<path d={`M${q[0]} ${q[1]+q[2]*.6} q4 ${q[2]} 0 ${q[2]*1.4}`} stroke={C.poo} strokeWidth="8" strokeLinecap="round"/>}</g>)}
<Arm k="l"/><Arm k="r"/>
<g transform={`translate(0 ${hy+idle}) rotate(${htilt} 0 -175)`}>
<rect x="-15" y="-184" width="30" height="22" fill={skin} {...OL}/>
<circle cx="-86" cy="-243" r="18" fill={skin} {...OL}/><circle cx="86" cy="-243" r="18" fill={skin} {...OL}/>
<ellipse cy="-250" rx="87" ry="81" fill={skin} {...OL}/>
{(hair==='bun')&&<circle cy="-346" r="30" fill={hc} {...OL}/>}
{hair!=='none'&&<path d={HAIR[hair==='messy'?'messy':'short']} fill={hc} {...OL}/>}
{mess>.55&&<><ellipse cx="-30" cy="-312" rx="22" ry="14" fill={C.poo} stroke={C.pooD} strokeWidth="3"/><ellipse cx="54" cy="-208" rx="16" ry="11" fill={C.poo} stroke={C.pooD} strokeWidth="3"/></>}
{cheeks&&<><ellipse cx="-58" cy="-212" rx="16" ry="10" fill={C.pink} opacity=".5"/><ellipse cx="58" cy="-212" rx="16" ry="10" fill={C.pink} opacity=".5"/></>}
{eye(-1)}{eye(1)}{brow(-1)}{brow(1)}
{glasses&&<g fill="none" {...OL} strokeWidth="4"><circle cx="-31" cy="-243" r="34"/><circle cx="31" cy="-243" r="34"/><path d="M-3 -243 H3"/></g>}
<path d="M-7 -222 Q0 -211 8 -222" fill="none" {...OL} strokeWidth="4"/>
{stache&&<path d="M-30 -206 Q-14 -222 0 -208 Q14 -222 30 -206 Q14 -196 0 -204 Q-14 -196 -30 -206Z" fill={C.ink}/>}
<g transform="translate(0 -192)"><Mouth m={mouth||md.m}/></g>
{md.tears&&[-1,1].map(g=><path key={g} d={`M${g*38} -214 q${g*8} 40 0 60`} stroke={C.blue} strokeWidth="9" fill="none" strokeLinecap="round"/>)}
</g></g></g>
{sweat>0&&<Sweat x={62} y={-300*s/s+(sy+bob)} n={sweat} s={1.1}/>}
</g>};
'''
FILES["bg.jsx"] = r'''
import React from 'react';
import {C,mix,rnd,useSc} from './lib';
const B={stroke:'#3a3040',strokeWidth:4,strokeLinejoin:'round'};
export const L=({x,w=1080,children})=>{const o=((x%w)+w)%w;return <g>{[-1,0,1].map(k=><g key={k} transform={`translate(${k*w-o} 0)`}>{children}</g>)}</g>};
export const Clock=({x,y,r=70,h=8,m=30,ring=0})=>{const{f}=useSc();return <g transform={`translate(${x+ring*Math.sin(f*2)*4} ${y})`}><circle r={r+10} fill="#c2453a" {...B}/><circle r={r} fill={C.off} {...B}/>{Array.from({length:12},(_,i)=><line key={i} x1={Math.sin(i*.5236)*r*.82} y1={-Math.cos(i*.5236)*r*.82} x2={Math.sin(i*.5236)*r*.94} y2={-Math.cos(i*.5236)*r*.94} stroke={C.ink} strokeWidth="4"/>)}<line x2={Math.sin((h%12+m/60)*.5236)*r*.5} y2={-Math.cos((h%12+m/60)*.5236)*r*.5} stroke={C.ink} strokeWidth="7" strokeLinecap="round"/><line x2={Math.sin(m*.1047)*r*.78} y2={-Math.cos(m*.1047)*r*.78} stroke={C.ink} strokeWidth="5" strokeLinecap="round"/><circle r="6" fill={C.ink}/></g>};
export const BgHome=({day=1})=><g>
<rect x="-700" width="2480" y="-700" height="2200" fill={mix('#d6c3a0','#efe1bb',day)} {...B} strokeWidth="0"/>
{[80,260,440,620,800,980].map(x=><rect key={x} x={x} y="0" width="90" height="1500" fill="#000" opacity=".03"/>)}
<rect y="1455" x="-700" width="2480" height="1365" fill="#a67f58"/>{Array.from({length:7},(_,i)=><line key={i} x1="-700" x2="1780" y1={1500+i*60} y2={1500+i*60} stroke="#7d5d40" strokeWidth="3"/>)}
<rect y="1440" x="-700" width="2480" height="926" fill="#6f523a" {...B}/>
<rect x="70" y="330" width="360" height="470" fill="#6f523a" {...B}/><rect x="90" y="350" width="320" height="430" fill={mix('#8fb1c9','#9fd0e8',day)}/><circle cx="330" cy="450" r="60" fill="#fff2a0" opacity={.6+day*.4}/><path d="M250 350V780M90 565H410" stroke="#6f523a" strokeWidth="14"/>
<path d="M70 330 Q130 560 80 800 L40 800 L40 330Z" fill="#4a5c80" {...B}/><path d="M430 330 Q370 560 420 800 L460 800 L460 330Z" fill="#4a5c80" {...B}/>
<polygon points="90,780 410,780 760,1450 140,1450" fill="url(#beam)" opacity={.5+day*.4}/>
<ellipse cx="700" cy="1510" rx="340" ry="46" fill="#e9d79b" stroke="#b79b55" strokeWidth="4"/>
<rect x="470" y="1235" width="90" height="205" fill="#8d6b49" {...B}/><rect x="460" y="1225" width="110" height="20" fill="#a98159" {...B}/>
<rect x="545" y="1160" width="26" height="290" fill="#6f523a" {...B}/><rect x="570" y="1370" width="500" height="70" fill="#8d6b49" {...B}/><rect x="580" y="1440" width="30" height="40" fill="#5a4230"/><rect x="1020" y="1440" width="30" height="40" fill="#5a4230"/>
<rect x="580" y="1290" width="500" height="100" rx="30" fill="#e8dfc6" {...B}/>
<rect x="760" y="760" width="200" height="140" fill="#c9b58a" {...B}/><rect x="775" y="775" width="170" height="110" fill="#9bb7a0"/><path d="M790 870 L840 810 L880 850 L910 820 L930 870Z" fill="#6f8f72"/>
</g>;
export const Blanket=({x=800,y=1290})=><g><path d={`M${x-230} ${y+110} Q${x-200} ${y-40} ${x-60} ${y-30} Q${x+100} ${y-60} ${x+290} ${y} L${x+290} ${y+110}Z`} fill="#4b6286" {...B}/><path d={`M${x-200} ${y+30} Q${x} ${y+0} ${x+280} ${y+40}`} fill="none" stroke="#6d85a8" strokeWidth="10"/></g>;
export const BgBath=()=><g>
<rect x="-700" width="2480" y="-700" height="2180" fill="#cfd8c4"/>{Array.from({length:14},(_,i)=><line key={i} x1="-700" x2="1780" y1={i*110} y2={i*110} stroke="#a9b59c" strokeWidth="4"/>)}{Array.from({length:10},(_,i)=><line key={i} y1="0" y2="1480" x1={i*120} x2={i*120} stroke="#a9b59c" strokeWidth="4"/>)}
<rect y="1450" x="-700" width="2480" height="1370" fill="#9ea88e"/>{Array.from({length:8},(_,i)=><line key={i} x1={i*160} x2={i*160-120} y1="1450" y2="1920" stroke="#7c8770" strokeWidth="4"/>)}
<rect x="720" y="300" width="230" height="300" fill="#e8f0e8" {...B}/><rect x="740" y="320" width="190" height="260" fill="#bfd9e6"/><path d="M835 320V580M740 450H930" stroke="#6b7a6b" strokeWidth="8"/>
<rect x="450" y="980" width="220" height="190" rx="16" fill="#f2efe4" {...B}/><circle cx="640" cy="1010" r="14" fill="#c0c0c8" {...B}/>
<path d="M430 1340 Q420 1260 520 1255 L700 1255 Q800 1260 690 1340 Q640 1450 560 1450 Q470 1440 430 1340Z" fill="#f2efe4" {...B}/><ellipse cx="560" cy="1262" rx="150" ry="30" fill="#e0dccd" {...B}/>
<path d="M850 1450 L870 1290 L1010 1290 L1030 1450Z" fill="#c9473b" {...B}/><ellipse cx="940" cy="1290" rx="70" ry="14" fill="#a8362c" {...B}/><path d="M940 1300 q-20 -80 40 -100" stroke="#3b7fb8" strokeWidth="10" fill="none"/>
<rect x="120" y="760" width="12" height="200" fill="#7d8a76"/><path d="M60 780 H220 V1100 Q140 1120 60 1100Z" fill="#e9dcb8" {...B}/>
</g>;
export const BgStreet=({x=0,house=false})=><g>
<rect x="-700" width="2480" y="-700" height="2150" fill="url(#skyg)"/>
<L x={x*.05+0}>{[[120,260,1],[560,180,.8],[880,340,.9]].map((c,i)=><g key={i} fill="#fff" opacity=".85"><ellipse cx={c[0]} cy={c[1]} rx={150*c[2]} ry={44*c[2]}/><ellipse cx={c[0]+70} cy={c[1]-30} rx={90*c[2]} ry={40*c[2]}/></g>)}</L>
<L x={x*.25}>{[[30,230,640],[300,180,520],[520,260,700],[820,200,560]].map((b,i)=><g key={i}><rect x={b[0]} y={1380-b[2]} width={b[1]+20} height={b[2]} fill={['#9fb0b5','#b3b9b0','#a2a9ba','#b5aea0'][i]}/>{Array.from({length:6},(_,j)=><rect key={j} x={b[0]+20+(j%2)*b[1]*.45} y={1380-b[2]+40+Math.floor(j/2)*110} width="46" height="64" fill="#e9e3cf" opacity=".7"/>)}</g>)}</L>
<L x={x*.6}>{[0,1].map(k=><g key={k} transform={`translate(${k*540} 0)`}><rect x="40" y="1130" width="260" height="250" fill={['#d8c48a','#c9d0b0'][k]} {...B}/><polygon points="20,1130 320,1130 290,1070 50,1070" fill="#7e8a96" {...B}/><rect x="120" y="1230" width="70" height="150" fill="#6f523a" {...B}/><rect x="225" y="1190" width="50" height="60" fill="#8fb1c9" {...B}/><rect x="380" y="960" width="18" height="420" fill="#6f523a" {...B}/><path d="M389 1180 Q300 1060 240 1100 M389 1180 Q470 1050 520 1090 M389 1180 Q389 1040 360 1000" stroke="#4e8a52" strokeWidth="26" fill="none" strokeLinecap="round"/></g>)}<rect x="1020" y="800" width="14" height="580" fill="#5a4230"/><path d="M960 840 H1080" stroke="#5a4230" strokeWidth="10"/></L>
<rect y="1380" x="-700" width="2480" height="975" fill="#d9c9a3" {...B}/><rect y="1455" x="-700" width="2480" height="1365" fill="#6e6f75"/><rect y="1455" x="-700" width="2480" height="912" fill="#58585e"/>
<L x={x}>{Array.from({length:4},(_,i)=><rect key={i} x={i*270+30} y="1700" width="150" height="16" rx="6" fill="#e8dfc0"/>)}</L>
{house&&<g><rect x="300" y="1010" width="480" height="400" fill="#d8c48a" {...B}/><polygon points="260,1010 820,1010 760,880 320,880" fill="#7e8a96" {...B}/>{[0,1,2,3,4,5,6].map(i=><line key={i} x1={300+i*70} x2={285+i*72} y1="885" y2="1008" stroke="#5f6b76" strokeWidth="4"/>)}<rect x="480" y="1150" width="120" height="260" fill="#6f523a" {...B}/><circle cx="580" cy="1290" r="7" fill={C.gold}/>{[350,650].map(v=><g key={v}><rect x={v} y="1100" width="100" height="110" fill="#8fb1c9" {...B}/><path d={`M${v+50} 1100V1210M${v} 1155H${v+100}`} stroke="#6f523a" strokeWidth="7"/></g>)}<rect x="260" y="1410" width="560" height="20" fill="#b79b6b" {...B}/></g>}
</g>;
export const SchoolFront=({x=0})=><g transform={`translate(${x} 0)`}>
<rect x="-40" y="760" width="1160" height="700" fill="#e3d29a" {...B}/><rect x="-40" y="1280" width="1160" height="180" fill={C.navy} {...B}/><rect x="-60" y="720" width="1200" height="60" fill="#7a5b3e" {...B}/>
{[0,1,2,3].map(i=><g key={i}>{[0,1].map(j=><g key={j}><path d={`M${80+i*250} ${1000+j*-0} v-90 q50 -70 100 0 v90Z`} transform={`translate(0 ${j*-200+200})`} fill="#8fb1c9" {...B}/></g>)}</g>)}
<rect x="470" y="1130" width="140" height="330" fill="#6f523a" {...B}/><rect x="430" y="1060" width="220" height="60" fill="#c9b27a" {...B}/>
<rect x="870" y="560" width="12" height="900" fill="#d8d4cc" {...B}/><rect x="882" y="580" width="170" height="104" fill="#2f7a4a" {...B}/><circle cx="960" cy="632" r="34" fill="#c93b34"/>
</g>;
export const BgSchool=({sx=0})=><g><rect x="-700" width="2480" y="-700" height="2150" fill="url(#skyg)"/><SchoolFront x={sx}/><rect y="1450" x="-700" width="2480" height="1370" fill="#c9b78c"/><rect y="1450" x="-700" width="2480" height="914" fill="#a8966a"/>{Array.from({length:9},(_,i)=><ellipse key={i} cx={i*130+40} cy={1560+rnd(i)*250} rx={30+rnd(i+2)*30} ry="8" fill="#b9a67a"/>)}</g>;
export const Bus=({x=0,y=1450,s=1,wheel=0,faces})=><g transform={`translate(${x} ${y}) scale(${s})`}>
<rect x="-380" y="-330" width="760" height="260" rx="36" fill={C.gold} {...B}/><rect x="-380" y="-190" width="760" height="38" fill="#2b2b33"/><rect x="-380" y="-130" width="760" height="60" fill="#e3a200" {...B}/>
{Array.from({length:6},(_,i)=><g key={i}><rect x={-350+i*112} y="-300" width="92" height="96" rx="12" fill="#bfe0ee" {...B}/>{faces&&faces[i]&&<g clipPath={`url(#bw${i})`}><clipPath id={`bw${i}`}><rect x={-350+i*112} y="-300" width="92" height="96"/></clipPath>{faces[i]}</g>}</g>)}
<rect x="300" y="-300" width="60" height="150" rx="10" fill="#bfe0ee" {...B}/><rect x="370" y="-130" width="22" height="50" rx="8" fill="#ddd" {...B}/><circle cx="372" cy="-150" r="14" fill="#fff6b0" {...B}/>
{[-230,230].map(v=><g key={v} transform={`translate(${v} -66) rotate(${wheel})`}><circle r="66" fill="#222" {...B}/><circle r="34" fill="#9b9ba5" {...B}/>{[0,60,120].map(a=><line key={a} x1="-30" x2="30" transform={`rotate(${a})`} stroke="#3a3040" strokeWidth="5"/>)}</g>)}
</g>;
export const Desk=({x,y,s=1.6,w=260})=><g transform={`translate(${x} ${y}) scale(${s/1.6}) translate(${-x} ${-y})`}><rect x={x-w/2} y={y-185} width={w} height="18" rx="6" fill="#b88b5c" {...B}/><rect x={x-w/2+14} y={y-167} width={w-28} height="96" fill="#8d6b49" {...B}/><rect x={x-w/2+10} y={y-76} width="14" height="78" fill="#5a4230"/><rect x={x+w/2-24} y={y-76} width="14" height="78" fill="#5a4230"/></g>;
export const BgClass=({fan=true})=>{const{f}=useSc();return <g>
<rect x="-700" width="2480" y="-700" height="2180" fill="#e7dcc0"/><rect y="1000" x="-700" width="2480" height="1380" fill="#d3c29a"/><rect y="1000" x="-700" width="2480" height="912" fill="#7a5b3e"/>
<rect y="1470" x="-700" width="2480" height="1350" fill="#9c7852"/>{Array.from({length:8},(_,i)=><line key={i} x1="-700" x2="1780" y1={1500+i*56} y2={1500+i*56} stroke="#74573b" strokeWidth="3"/>)}
<rect x="130" y="330" width="820" height="440" rx="10" fill="#7a5b3e" {...B}/><rect x="152" y="352" width="776" height="396" fill="#2f5a48"/>
<path d="M200 430 q60 -30 120 0 t120 0 M200 520 h300 M200 590 q40 -30 80 0 t80 0 t80 0 M640 450 l100 0 M640 520 l140 0" stroke="#e8e6d8" strokeWidth="7" fill="none" opacity=".75" strokeLinecap="round"/>
<rect x="152" y="748" width="776" height="16" fill="#a98159"/>
<Clock x={990} y={250} r={52} h={1} m={20}/>
<rect x="30" y="210" width="190" height="130" fill="#f3e2a0" {...B}/><rect x="860" y="860" width="170" height="110" fill="#2f7a4a" {...B}/><circle cx="940" cy="915" r="30" fill="#c93b34"/>
<rect x="40" y="440" width="70" height="300" fill="#8fb1c9" {...B} transform="translate(0 0)" opacity=".0"/>
<line x1="540" x2="540" y1="0" y2="110" stroke="#444" strokeWidth="8"/>{fan&&<g transform="translate(540 120)"><rect x="-26" y="-16" width="52" height="32" rx="8" fill="#555"/>{[0,120,240].map(a=><ellipse key={a} cx={0} cy={0} rx="230" ry={9} fill="#8a8a96" {...B} strokeWidth="3" transform={`rotate(${a+f*14}) scale(1 ${.4+Math.abs(Math.sin((f*14+a)*.01745))*.0})`} opacity=".85" style={{transformOrigin:'0 0'}}/>)}</g>}
</g>};
export const BgCorr=({x=0})=><g>
<rect x="-700" width="2480" y="-700" height="2180" fill="#ecdca0"/><rect x="-700" width="2480" y="-700" height="1030" fill="#b9ad8a"/><rect y="1130" x="-700" width="2480" height="1230" fill={C.navy}/><rect y="1120" x="-700" width="2480" height="918" fill="#c9b27a" {...B}/>
<L x={x}>{[0,1].map(k=><g key={k} transform={`translate(${k*540} 0)`}><rect x="40" y="540" width="260" height="910" rx="6" fill="#8d6b49" {...B}/><rect x="80" y="600" width="180" height="200" fill="#bfe0ee" {...B}/><rect x="80" y="840" width="180" height="500" fill="#7a5b3e" opacity=".5"/><circle cx="270" cy="1010" r="12" fill={C.gold}/><rect x="350" y="640" width="160" height="230" fill="#e9dcb8" {...B}/><rect x="370" y="660" width="50" height="60" fill="#f0a39a"/><rect x="430" y="690" width="60" height="50" fill="#9fc3a5"/>{k===0&&<rect x="380" y="330" width="120" height="40" fill="#fff6c0" stroke="#3a3040" strokeWidth="4"/>}</g>)}</L>
<rect y="1450" x="-700" width="2480" height="1370" fill="#d8c9a0"/>
<L x={x}>{Array.from({length:6},(_,i)=><line key={i} x1={i*180} x2={i*180-160} y1="1460" y2="1920" stroke="#b7a67c" strokeWidth="4"/>)}</L>
{[1560,1700,1840].map(v=><line key={v} x1="-700" x2="1780" y1={v} y2={v} stroke="#b7a67c" strokeWidth="4"/>)}
</g>;
export const Win=({id,x,y,w,h,children})=><g><clipPath id={id}><rect x={x} y={y} width={w} height={h}/></clipPath><rect x={x} y={y} width={w} height={h} fill="#bfd0c4"/><g clipPath={`url(#${id})`}>{children}</g><rect x={x-8} y={y-8} width={w+16} height={h+16} fill="none" stroke="#6f523a" strokeWidth="16"/></g>;
'''
FILES["scenes.jsx"] = r'''
import React from 'react';
import {Freeze} from 'remotion';
import {C,clamp,lerp,eo,eio,back,kf,rnd,mix,jit,useSc,Stage,foc} from './lib';
import {Person} from './person';
import * as X from './fx';
import {BgHome,Blanket,BgBath,BgStreet,Bus,SchoolFront,BgSchool,BgClass,Desk,BgCorr,Clock,Win,L} from './bg';
const GY=1450,H=1.6,PI=Math.PI;
const K=i=>({skin:['#c18d66','#d4a47e','#b57d57','#c99770'][i%4],hc:['#1c1a24','#2a2230','#3a2a22'][i%3],hair:['short','messy','short','bun'][i%4],bag:false});
const TEACH={hair:'short',hc:'#8a8794',top:'#9db4c9',bot:'#3b3b48',outfit:'shirt',bag:false,glasses:true,stache:true,skin:'#b98a63'};
const Hold=({a,n,children})=>{const{f,frames:FR}=useSc();return f>=a&&f<a+n?<Freeze frame={a}>{children}</Freeze>:children};
const Toilet=({x,y,s=1})=><g transform={`translate(${x} ${y}) scale(${s})`} stroke={C.ink} strokeWidth="6" strokeLinejoin="round"><rect x="-30" y="-120" width="90" height="70" rx="8" fill="#f2efe4"/><path d="M-70 -50 H70 Q60 30 10 40 H-10 Q-60 30 -70 -50Z" fill="#f2efe4"/><rect x="-24" y="40" width="48" height="28" fill="#e0dccd"/></g>;
const Kids=({n=3,y=1330,xs,s=1.05,mood='worry',look=[1,0]})=>xs.map((x,i)=><g key={i}><Person x={x} y={y} s={s} sit {...K(i)} mood={mood} look={look} seed={i} arms={{r:[-40,-60],l:[40,60]}}/><Desk x={x} y={y} s={s} w={190}/></g>);
const Sit=(o)=>{const{f,frames:FR}=useSc();return <g><Person x={o.x??540} y={1530} s={H} sit {...o}/><Desk x={o.x??540} y={1530}/></g>};
export const intro=()=>{const{f,p,frames:FR}=useSc();const w=Math.sin(f*.4)*14;return <Stage cam={[[0,...foc(540,1010,1)],[1,...foc(540,1060,1.35)]]}><BgStreet x={0} house/>{[0,1,2,3,4].map(i=><X.Spark key={i} x={300+i*120+rnd(i)*60} y={900+rnd(i+4)*300} r={26} ph={i*9}/>)}<Person x={540} y={GY+60} s={H*back(p/.1)} mood="grin" cheeks arms={{r:[-148+w,-14],l:[6,8]}} bob={-Math.abs(Math.sin(f*.12))*6}/></Stage>};
export const classone=()=>{const{f,p,frames:FR}=useSc();return <Stage cam={[[0,...foc(540,1000,1)],[1,...foc(520,1180,1.55)]]}><BgClass/><Kids xs={[190,520,860]} mood="happy" look={[0,0]}/><rect x="500" y="860" width="80" height="100" fill="#fff" stroke="#3a3040" strokeWidth="4"/><text x="540" y="940" textAnchor="middle" fontSize="80" fontWeight="900" fontFamily="Arial Black,Arial" fill={C.red}>1</text><Sit x={540} mood="grin" cheeks arms={{r:[-100+Math.sin(f*.3)*8,-80],l:[-30,-70]}} bob={Math.sin(f*.2)*3}/><X.Spark x={640} y={1050} ph={3}/></Stage>};
const InBed=({up,p,wake})=>{const lying=p<up;const q=clamp((p-up)/.2);return <><ellipse cx="700" cy="1300" rx="110" ry="30" fill="#f4eede" stroke="#3a3040" strokeWidth="4" opacity={lying?1:0}/>{lying?<Person x={1010} y={1300} s={1.25} tilt={-88} mood="content" bag={false} bob={Math.sin(p*60)*1.5}/>:<Person x={700} y={1446} s={1.5} sit bag={false} mood={wake||'sleepy'} mouth={q<.7?'wail':undefined} arms={{r:[-168*(1-q*.6),-6],l:[168*(1-q*.6),6]}} sq={1+Math.sin(q*9)*.03*(1-q)}/>}<Blanket y={1360}/></>};
export const wake=()=>{const{f,p,ev,frames:FR}=useSc();const u=ev.up,ring=p<u;return <Stage shake={ring?2.5:0} cam={[[0,...foc(560,1150,1)],[u-.02,...foc(600,1150,1)],[u+.06,...foc(680,1200,1.5)],[1,...foc(660,1150,1.2)]]}><BgHome day={eo(p*2)}/>
<g><rect x="478" y="1190" width="74" height="50" fill="none"/><Clock x={515} y={1170} r={36} h={7} m={0} ring={ring?1:0}/></g>{ring&&<X.Ring x={515} y={1170} loop={30} n={2} max={150} col={C.red} w={7}/>}<InBed up={u} p={p}/>{ring&&<X.Zzz x={640} y={1190} s={.9}/>}{!ring&&<X.Star x={880} y={1090} r={70} t={clamp((p-u-.03)/.06)} rot={f*2}/>}</Stage>};
export const toilet=()=>{const{f,p,ev,frames:FR}=useSc();const done=p>ev.plop;return <Stage cam={[[0,...foc(560,1180,1.05)],[1,...foc(560,1160,1.35)]]}><BgBath/><Person x={560} y={1366} s={1.5} sit bag={false} mood={done?'content':'strain'} legs={{r:[-90,90+Math.sin(f*.25)*14],l:[-90,90-Math.sin(f*.25)*14]}} arms={{r:[-20,-10],l:[20,10]}} cheeks sweat={done?0:2}/>{done&&<><X.Ring x={560} y={1330} t0={ev.plop*(FR)} n={2} max={200} col={C.blue} w={6}/><X.Spark x={720} y={1060} ph={0}/><X.Spark x={400} y={1100} ph={20}/></>}</Stage>};
export const walk=()=>{const{f,p,frames:FR}=useSc();const ph=f*.28;return <Stage cam={[[0,...foc(540,1050,1)],[1,...foc(600,1100,1.2)]]}><BgStreet x={f*6}/><Bus x={lerp(1750,1020,eo(p))} s={.85} wheel={f*3}/><Person x={540} y={GY+30} s={H} mood="happy" ph={ph} lamp={26} bend={20} aamp={20} elbow={14} bob={-Math.abs(Math.sin(ph))*8}/></Stage>};
const InBed2=InBed;
export const late=()=>{const{f,p,ev,frames:FR}=useSc();const w=ev.wake,ck=ev.clk,ring=true;const sh=p>w&&p<w+.06?10:0;
return <Stage shake={sh+(p<w?1.5:0)} dark={p>ck?.2:0} cam={[[0,...foc(580,1150,1)],[w-.02,...foc(600,1160,1)],[w,...foc(690,1130,1.9)],[ck-.04,...foc(690,1130,1.9)],[ck,...foc(515,1170,3.6)],[1,...foc(515,1170,3.9)]]}><BgHome day={1}/>
<Clock x={515} y={1170} r={36} h={p>ck?8:7} m={p>ck?40:f*40%60} ring={1}/><X.Ring x={515} y={1170} loop={30} n={2} max={150} col={C.red} w={7}/><InBed up={w} p={p} wake="shock"/>{p<w&&<X.Zzz x={640} y={1190} s={.9}/>}{p>=w&&<><X.Burst cx={690} cy={1130} r0={230} r1={900} op={.5}/><X.Star x={900} y={1020} r={80} t={clamp((p-w)/.05)} rot={f*2}/><X.Sweat x={650} y={1060} n={3}/></>}</Stage>};
const ItemSwirl=({x,y,r=150})=>{const{f,frames:FR}=useSc();return <g>{[['#f6f1e4',50,60],['#2b3a5c',50,70],['#b6503c',60,60],['#c99770',30,30],['#1c1a24',40,24]].map((it,i)=>{const a=f*.35+i*1.256;return <rect key={i} x={x+Math.cos(a)*r*1.1-it[1]/2} y={y+Math.sin(a)*r*.55-it[2]/2} width={it[1]} height={it[2]} rx="8" fill={it[0]} stroke={C.ink} strokeWidth="4" transform={`rotate(${f*9+i*70} ${x+Math.cos(a)*r*1.1} ${y+Math.sin(a)*r*.55})`}/>})}</g>};
export const rush=()=>{const{f,p,ev,frames:FR}=useSc();const out=eo((p-ev.out)/.12),fg=p>ev.forget,ph=f*.8;
return <Stage cam={[[0,...foc(540,1100,1)],[.7,...foc(520,1100,1.08)],[1,...foc(520,1100,1)]]}><BgHome day={1}/>{p<ev.out+.12&&<><X.Speed n={10} op={.4}/><X.Puff x={470} y={1420} t0={0} r={90}/><Person x={lerp(480,1500,out)} y={GY+40} s={H} mood="panic" ph={ph} lamp={42} bend={70} aamp={48} elbow={70} lean={-10} bob={-Math.abs(Math.sin(ph))*12} sweat={3}/>{p<ev.forget&&<ItemSwirl x={480} y={1180}/>}</>}
<X.Bubble x={620} y={760} t={clamp((p-ev.forget)/.05)-clamp((p-ev.pop)/.03)*1} tail={[-120,260]}><Toilet x={0} y={20} s={1.4}/></X.Bubble>{p>ev.pop&&<X.Drops x={620} y={760} t0={ev.pop*FR} col="#fff"/>}</Stage>};
export const street=()=>{const{f,p,ev,frames:FR}=useSc();const sF=ev.stop*FR,sc=Math.min(f,sF)*14+(f>sF?0:0),bx=2204-sc,ph=f*.5,run=f<sF?1:.6;const hx=f<sF?540:lerp(540,880,eio((p-ev.stop)/(ev.board-ev.stop)));const j=eo((p-ev.board)/.08);
return <Stage cam={[[0,...foc(540,1100,1)],[ev.stop,...foc(620,1100,1.05)],[1,...foc(760,1100,1.15)]]}><BgStreet x={sc}/><X.Speed n={12} op={f<sF?.45:0}/>{p<ev.board+.03&&<Person x={hx} y={GY+30-Math.sin(j*PI)*200} s={H} mood="panic" ph={ph} lamp={40*run} bend={65*run} aamp={44*run} elbow={65*run} lean={-9} bob={-Math.abs(Math.sin(ph))*10} sweat={2}/>}<Bus x={bx} s={.85} wheel={0}/></Stage>};
export const bus=()=>{const{f,p,ev,frames:FR}=useSc();const a=ev.arrive,sp=1-eo((p-a+.1)/.2);const sc=f*20*(p<a?1:Math.max(0,1-(p-a)/.12));const sq=p>a&&p<a+.12?1-Math.sin((p-a)/.12*PI)*.06:1;
const face=<g><Person x={0} y={0} s={1} bag={false} mood="happy" shadow={false} cheeks/></g>;
return <Stage shake={p<a?1.4:0} cam={[[0,...foc(540,1130,1)],[1,...foc(540,1130,1.2)]]}><BgStreet x={sc}/><SchoolFront x={lerp(1250,0,eo((p-.5)/.4))}/><rect y="1450" width="1080" height="470" fill="#6e6f75" opacity="0"/><g transform={`translate(0 ${Math.sin(f*.9)*(p<a?3:0)})`}><Bus x={540+(p>a?0:0)} s={1.15*1} wheel={f*18*(p<a?1:0)} faces={[null,null,<g transform="translate(-304 -147) scale(.42)" key="h"><Person x={168*0+0} y={0} s={1} bag={false} mood="happy" shadow={false} cheeks/></g>,null,<g key="k" transform="translate(144 -147) scale(.42)"><Person x={0} y={0} s={1} bag={false} {...K(1)} mood="laugh" shadow={false}/></g>]}/></g>{p>a&&<X.Puff x={300} y={1450} t0={a*FR} r={70}/>}</Stage>};
export const fine=()=>{const{f,p,frames:FR}=useSc();const aw=p>.92;return <Stage cam={[[0,...foc(540,1040,1)],[1,...foc(540,1190,1.45)]]}><BgClass/><Kids xs={[190,860]} mood="happy" look={[0,0]}/><Sit mood={aw?'awkward':'grin'} cheeks arms={{r:[-125,-40+Math.sin(f*.3)*8],l:[-30,-70]}} sweat={aw?1:0}/><X.Spark x={700} y={1060} ph={0}/><X.Spark x={380} y={1100} ph={25}/></Stage>};
const Tiffin=({x,y})=><g stroke="#3a3040" strokeWidth="4"><rect x={x-60} y={y-40} width="120" height="40" rx="8" fill="#9bb3c2"/><path d={`M${x-50} ${y-40} q50 -50 100 0Z`} fill="#fff"/><circle cx={x+28} cy={y-46} r="14" fill="#f4d35e"/></g>;
export const lunch=()=>{const{f,p,ev,frames:FR}=useSc();const l=p>ev.lit;return <Stage cam={[[0,...foc(540,1160,1.3)],[ev.lit-.01,...foc(560,1200,1.45)],[ev.lit,...foc(540,1020,1)],[1,...foc(560,1150,1.35)]]}><BgClass/>{!l?<><Kids xs={[180,880]} mood="laugh"/><Sit mood="grin" mouth={Math.floor(f/10)%2?'o':'grin'} cheeks arms={{r:[-70,-110],l:[-30,-70]}}/><Tiffin x={560} y={1345}/></>:<><Kids xs={[160,420,860]} mood="sleepy" look={[1,0]}/><Person x={780} y={1490} s={1.75} {...TEACH} mood="happy" arms={{r:[-150+Math.sin(f*.5)*10,-30],l:[10,10]}} lean={-4}/><Sit x={560} mood="happy" look={[1,-.3]}/></>}</Stage>};
export const urge=()=>{const{f,p,ev,frames:FR}=useSc();const h=p>ev.hit,q=clamp((p-ev.hit)/.04);const t0=ev.hit*FR;
return <Stage shake={h?6:0} cam={[[0,...foc(540,1040,1)],[ev.hit,...foc(540,1060,1)],[ev.hit+.05,...foc(540,1140,1.9)],[1,...foc(540,1200,2.3)]]} tint={h?['#c0392b',.14+Math.sin(f*.6)*.06]:null}><BgClass/><Kids xs={[190,880]} mood="happy"/>{h&&<X.Burst cx={540} cy={1180} r0={300} r1={1100} col="#fff" op={.45}/>}<Sit mood={h?'shock':'grin'} sweat={h?3:0} arms={h?{r:[-5,105],l:[5,-105]}:undefined} sq={h?1-Math.sin(q*3)*.05:1}/>{h&&<><X.Ring x={540} y={1330} t0={t0} n={3} gap={7} col={C.red} max={380}/><X.Star x={720} y={1000} r={110} t={q} rot={-10} col={C.red}/><X.Gurgle x={540} y={1330}/></>}</Stage>};
export const sweat=()=>{const{f,p,frames:FR}=useSc();const lx=Math.sin(f*.22),ly=Math.cos(f*.17)*.4;return <Stage shake={2} dark={.15} cam={[[0,...foc(540,1210,2.6)],[1,...foc(540,1210,3.3)]]} tint={['#1d2740',.25]}><BgClass fan={false}/><Sit mood={p<.5?'panic':'worry'} look={[lx,ly]} sweat={7} htilt={Math.sin(f*.3)*2} cheeks/></Stage>};
export const hold=()=>{const{f,p,ev,frames:FR}=useSc();const b=p<ev.clench,g=clamp(p*1.4);const sk=mix(C.skin,'#a9b06c',g*.8);
return <Stage shake={b?1.5:2.5} cam={[[0,...foc(540,1370,2.5)],[ev.clench-.02,...foc(540,1370,2.5)],[ev.clench+.1,...foc(560,1180,1.5)],[1,...foc(560,1200,1.9)]]} tint={['#7f9a3c',g*.12]}><BgClass fan={false}/><Kids xs={[170,880]} mood="worry" look={[1,0]}/><g transform={`translate(${jit(f,b?0:2.5)} ${jit(f,b?0:2.5,3)})`}><Sit skin={sk} mood={b?'worry':'strain'} sweat={5} arms={{r:[-5,105],l:[5,-105]}} tilt={Math.sin(f*.5)*(b?1:2.5)} hy={b?0:-4}/></g>{b&&<X.Gurgle x={540} y={1350} s={1.4} n={3}/>}{p>ev.squirm&&<X.Marks x={540} y={1180} r={170} t={1}/>}<X.Ring x={540} y={1370} loop={50} n={2} max={260} col="#8a4b2a" w={8}/></Stage>};
export const forbidden=()=>{const{f,p,ev,frames:FR}=useSc();const bt=clamp((p-ev.bub)/.06),st=clamp((p-ev.ban)/.05);return <Stage shake={p>ev.ban&&p<ev.ban+.05?8:0} dark={.1} cam={[[0,...foc(540,1100,1)],[1,...foc(600,950,1.25)]]} tint={['#1d2740',.2]}><BgClass fan={false}/><Sit x={330} mood="worry" look={[.8,-1]} sweat={2} cheeks/><X.Bubble x={700} y={640} w={560} h={440} t={bt} tail={[-250,420]}><Toilet x={-80} y={50} s={1.4}/><g transform="translate(150 70) scale(.75)"><Person x={0} y={140} s={1} {...TEACH} mood="angry" arms={{r:[-140,-20],l:[10,10]}} shadow={false}/></g>{st>0&&<g transform={`scale(${back(st)})`}><circle r="150" fill="none" stroke={C.red} strokeWidth="26" opacity=".95"/><line x1="-106" y1="-106" x2="106" y2="106" stroke={C.red} strokeWidth="26" strokeLinecap="round"/></g>}</X.Bubble></Stage>};
export const cant=()=>{const{f,p,ev,frames:FR}=useSc();const c=p>ev.cant;const ct=clamp((p-ev.cant)/.04);const fa=ev.frz*FR;
return <Stage shake={c?3:0} dark={c?.3:0} cam={[[0,...foc(540,1100,1)],[ev.cant-.03,...foc(540,1150,1.3)],[ev.cant+.03,...foc(540,1130,3)],[1,...foc(540,1130,3.6)]]} tint={c?['#10162a',.3]:null}><Freeze frame={Math.min(f,Math.floor(fa))}><BgClass fan={false}/><Sit x={400} mood={c?(p>ev.cant+.04?'panic':'strain'):'strain'} sweat={4} htilt={c?jit(f,3):0} arms={{r:[-5,105],l:[5,-105]}}/><X.Bubble x={730} y={650} t={clamp((p-ev.home)/.06)-clamp((p-ev.cant+.04)/.03)} w={500} h={400} tail={[-260,330]}><g><circle cy="-10" r="130" fill="#fff6b0" opacity=".7"/><Toilet x={0} y={40} s={1.3}/><ellipse cy="-130" rx="60" ry="14" fill="none" stroke={C.gold} strokeWidth="10"/></g></X.Bubble></Freeze>{c&&<polyline points="540,0 500,300 580,560 480,860 590,1180 470,1500 560,1920" fill="none" stroke="#fff" strokeWidth={10*ct} opacity={ct}/>}</Stage>};
export const dash=()=>{const{f,p,ev,frames:FR}=useSc();const F=FR,aF=ev.acc*F;const inC=p<ev.corr;const sc=f*24;const post=f>aF;const ph=Math.min(f,aF)*.75;const q=clamp((f-aF)/20);
const dx=lerp(540,1250,eo((p-ev.go)/(ev.corr-ev.go)));
return <Stage shake={f>=aF&&f<aF+14?10:0} cam={inC?[[0,...foc(540,1120,1)],[ev.corr,...foc(640,1120,1.05)]]:[[ev.corr,...foc(540,1100,1)],[ev.acc-.01,...foc(540,1100,1.1)],[ev.acc,...foc(540,1030,2.1)],[1,...foc(540,1060,2.4)]]} flash={f>=aF&&f<aF+3?.8:0}>
{inC?<><BgClass/><Person x={880} y={1490} s={1.75} {...TEACH} mood="shock" arms={{r:[-120,-40],l:[120,40]}}/><g transform={`rotate(${eo((p-ev.go)/.06)*-70} 760 1530)`}><Desk x={540} y={1530}/></g>{Array.from({length:6},(_,i)=><rect key={i} x={560+i*60+f*(6+i)} y={800+rnd(i)*300-f*3} width="50" height="64" fill="#fff" stroke="#999" strokeWidth="2" transform={`rotate(${f*(4+i)} ${600+i*60} 900)`}/>)}<Person x={dx} y={GY+60-Math.sin(clamp((p-ev.go)/.1)*PI)*140} s={H} mood="panic" ph={f*.7} lamp={40} bend={60} aamp={40} elbow={60} lean={-12} sweat={2}/></>
:<><BgCorr x={post?sc*0+Math.min(sc,aF*24):sc}/><X.Speed n={14} op={post?0:.5} sp={90}/><Hold a={Math.floor(aF)} n={14}><Person x={540} y={GY+50} s={H} mood={post?(q>.5?'defeat':'shock'):'panic'} ph={ph} lamp={post?0:46} bend={post?0:75} aamp={post?0:50} elbow={post?0:75} lean={post?0:-14} sq={post?1-Math.sin(clamp(q*3)*PI)*.1:1} sweat={3} mess={post?q*.55:0} bob={post?0:-Math.abs(Math.sin(ph))*14}/>{post&&<><X.Puddle x={540} y={GY+56} w={240} t={q}/><X.Stink x={600} y={1000} s={1.2}/><X.Star x={720} y={1060} r={90} t={clamp((f-aF)/6)} col={C.red}/></>}</Hold></>}</Stage>};
const Glass=({x,y})=><g transform={`translate(${x} ${y})`} stroke={C.ink} strokeWidth="6" strokeLinejoin="round"><path d="M-50 -90 L50 -90 L36 60 L-36 60Z" fill="#dff2fb" opacity=".95"/><path d="M-44 -40 L44 -40 L36 60 L-36 60Z" fill="#8fd3ff"/></g>;
export const watery=()=>{const{f,p,ev,frames:FR}=useSc();const A=p<ev.water;const pt=clamp((p-ev.pool)/.3);
return <Stage filter={A?'sepia(.85) contrast(1.05)':undefined} cam={A?[[0,...foc(560,1180,1.1)],[ev.water,...foc(560,1170,1.5)]]:[[ev.water,...foc(540,1100,1)],[1,...foc(540,1400,2)]]}>
{A?<><BgBath/>{Array.from({length:5},(_,i)=>p>.04+i*.07?<g key={i}><ellipse cx={800+(i%2)*60} cy={1440-i*0} rx="34" ry="12" fill="#f4f1e6" stroke={C.ink} strokeWidth="4" transform={`translate(0 ${-i*38})`}/></g>:null)}<Person x={560} y={1366} s={1.5} sit bag={false} mood="defeat" legs={{r:[-90,90],l:[-90,90]}} arms={{r:[-10,-10],l:[10,10]}} sweat={4} htilt={Math.sin(f*.1)*3}/></>
:<><BgCorr x={0}/><Person x={540} y={GY+50} s={H} mood="worry" sweat={3} mess={.7} arms={{r:[-12,-10],l:[12,10]}}/><X.Puddle x={540} y={GY+56} w={lerp(260,820,pt)} t={1}/>{[0,1,2].map(i=><X.Ring key={i} x={540+(i-1)*140} y={GY+56} loop={60} n={1} max={120} col="#fff3b0" w={5}/>)}<X.Bubble x={800} y={700} t={clamp((p-ev.water)/.06)} w={340} h={300} tail={[-200,260]}><Glass x={0} y={10}/></X.Bubble><X.Stink x={460} y={1100} s={1.2}/></>}</Stage>};
export const corridor=()=>{const{f,p,frames:FR}=useSc();const sx=lerp(0,1100,eio(p)),hx=1560;
return <Stage cam={[[0,...foc(540,1080,1)],[.5,...foc(540,1080,1)],[1,...foc(540,1300,1.5)]]}><BgCorr x={sx}/><L x={sx}>{[0,1].map(k=><g key={k} transform={`translate(${k*540} 0)`}><Win id={`cw${k}`} x={80} y={600} w={180} h={200}><Person x={170} y={900} s={.55} {...K(k+1)} mood={k?'shock':'worry'} look={[1,.5]} arms={{r:[-150,-110],l:[10,10]}}/></Win></g>)}</L>
{Array.from({length:10},(_,i)=>{const wx=i*160+120,t=clamp(p*1.5-i*.07)*1;return <X.Puddle key={i} x={wx-sx} y={GY+30+((i*37)%90)} w={150+rnd(i)*160} t={t}/>})}
{Array.from({length:8},(_,i)=><X.Fly key={i} cx={(i*190+150)-sx} cy={1380} r={50+i*4} sd={i}/>)}<Person x={hx-sx} y={GY+50} s={H} mood="worry" mess={.8} sweat={2}/>{[0,1,2,3].map(i=><X.Stink key={i} x={(i*380+100)-sx} y={1380} s={1.2}/>)}</Stage>};
export const slip=()=>{const{f,p,ev,frames:FR}=useSc();const F=FR,sF=ev.step*F;const q=v=>clamp((p-v));
const r=kf(p,[[ev.slip,0],[ev.slip+.07,-40],[ev.slip+.14,-75],[ev.land,-96]],eio);const hy=kf(p,[[ev.slip,1300],[ev.slip+.09,1160],[ev.land,1400]],eio);const hx=kf(p,[[0,160],[ev.step,620],[ev.slip,640],[ev.land,860]],eio);
const air=p>ev.slip&&p<ev.land,ph=Math.min(f,sF)*.12;const L0=p<ev.slip;const lt=clamp((p-ev.land)/.04);
return <Stage shake={p>=ev.land&&p<ev.land+.05?14:0} cam={[[0,...foc(400,1350,1.5)],[ev.step,...foc(640,1380,2.0)],[ev.slip,...foc(640,1350,1.8)],[ev.land,...foc(760,1250,1.1)],[1,...foc(760,1250,1.0)]]}><BgCorr x={0}/><g transform={`translate(0 0)`}><path d={`M640 1440 Q${hx} 1470 ${hx+30} 1465`} stroke={C.poo} strokeWidth={22*clamp((p-ev.land)/.08)} fill="none" strokeLinecap="round" opacity=".9"/></g><ellipse cx="700" cy="1470" rx="34" ry="12" fill={C.poo} stroke={C.pooD} strokeWidth="4"/>
<Hold a={Math.floor(sF)} n={10}><g transform={`translate(${hx} ${L0?1450-147:hy}) rotate(${L0?0:r})`}><Person x={0} y={147} s={H} mood={p<ev.step?'worry':(air?'shock':p<ev.land?'shock':'defeat')} ph={ph} lamp={p<ev.slip?14:0} bend={p<ev.slip?10:0} aamp={p<ev.slip?10:0} arms={air?{r:[-165,-25],l:[165,25]}:undefined} legs={air?{r:[-30,20],l:[-60,10]}:undefined} sweat={p<ev.slip?3:0} mess={p>ev.land?.9:.55} shadow={!air}/></g></Hold>
{p>ev.land&&<><X.Star x={760} y={1300} r={130} t={clamp((p-ev.land)/.04)} col={C.gold}/><X.Puff x={760} y={1450} t0={ev.land*F} r={110}/></>}{p>ev.step&&p<ev.step+.05&&<X.Drops x={700} y={1450} t0={ev.step*F} col={C.poo} sp={9}/>}</Stage>};
export const covered=()=>{const{f,p,ev,frames:FR}=useSc();const bl=p>.45&&p<.5;return <Stage dark={.2} tint={['#1d2740',.18]} cam={[[0,...foc(540,1320,1.7)],[1,...foc(540,1180,1.05)]]}><BgCorr x={0}/><X.Puddle x={560} y={GY+70} w={760}/><Person x={540} y={GY+44*H+4} s={H} mood={p<ev.fly?'defeat':'sleepy'} mess={1} legs={{r:[-90,0],l:[-80,0]}} arms={{r:[-20,-30],l:[20,30]}} sit look={[Math.sin(f*.05)*.5,.4]} sweat={0}/><X.Fly cx={540} cy={1110} r={p>ev.fly?10:150-p*60} sd={2}/><X.Fly cx={680} cy={1200} r={70} sd={5} s={.9}/><X.Stink x={440} y={1150} s={1.3}/><X.Stink x={660} y={1150} s={1.3}/><X.Drops x={540} y={1250} t0={30} n={3} sp={1}/></Stage>};
const Bucket=({x,y})=><g transform={`translate(${x} ${y})`} stroke={C.ink} strokeWidth="6" strokeLinejoin="round"><path d="M-40 0 L40 0 L30 60 L-30 60Z" fill="#4a86b8"/><ellipse rx="40" ry="10" fill="#8fd3ff"/></g>;
export const cleaner=()=>{const{f,p,ev,frames:FR}=useSc();const F=FR,w=p>ev.wash,sendp=p>ev.send;const cx=lerp(1400,780,eo(p/.12));const stand=p>.45;const mess=p<ev.wash?1:lerp(1,0,clamp((p-ev.wash)/.05));const flash=f>=ev.wash*F&&f<ev.wash*F+3?.7:0;
return <Stage flash={flash} shake={f>=ev.wash*F&&f<ev.wash*F+10?8:0} cam={[[0,...foc(640,1150,1.1)],[ev.wash,...foc(640,1150,1.2)],[1,...foc(600,1180,1.4)]]}><BgCorr x={0}/><Person x={560} y={stand?GY+50:GY+44*H+4} s={H} outfit={sendp?'towel':'uniform'} bag={false} sit={!stand} legs={stand?undefined:{r:[-90,0],l:[-80,0]}} mood={p<ev.wash?'defeat':(p<ev.send?'shock':'defeat')} mess={sendp?0:mess} arms={{r:[-12,-10],l:[12,10]}}/><Person x={cx} y={GY+50} s={1.7} flip hair="bun" outfit="saree" top="#9b3d4a" skin="#b98059" hc={C.ink} bag={false} mood={sendp?'happy':'worry'} ph={p<.12?f*.2:0} lamp={p<.12?22:0} arms={{r:[-70,-80+(w&&p<ev.wash+.05?-40:0)],l:[sendp?-130:12,sendp?-30:10]}} />{!w&&<Bucket x={cx-80} y={GY-90}/>}{w&&<><X.Drops x={600} y={1200} t0={ev.wash*F} n={11} sp={22}/><X.Puff x={560} y={1250} t0={ev.wash*F} col="#dff2fb" r={160}/></>}{p>ev.send&&<X.Spark x={560} y={1050} ph={0}/>}</Stage>};
export const towelwalk=()=>{const{f,p,ev,frames:FR}=useSc();const ph=f*.1,sx=f*3.2;const lg=p>ev.laugh;
return <Stage dark={.25} cam={[[0,...foc(540,1100,1)],[ev.zoom,...foc(540,1100,1.1)],[1,...foc(540,1010,2.6)]]} post={<rect width="1080" height="1920" fill="url(#spot)"/>}><BgCorr x={sx}/><L x={sx}>{[0,1].map(k=><g key={k} transform={`translate(${k*540} 0)`}><Win id={`tw${k}`} x={360} y={630} w={170} h={230}><Person x={445} y={940} s={.6} {...K(k+2)} mood={lg?'laugh':'shock'} seed={k} arms={{r:[-100,-10],l:[10,10]}}/></Win><Win id={`tx${k}`} x={80} y={630} w={170} h={230}><Person x={165} y={940} s={.6} {...K(k)} mood={lg?'laugh':'worry'} seed={k+3} arms={{r:[-110,-10],l:[10,10]}} tilt={lg?jit(f,4,k):0}/></Win></g>)}</L><Person x={540} y={GY+40} s={H} outfit="towel" bag={false} mood="defeat" ph={ph} lamp={16} bend={12} aamp={6} elbow={4} bob={-Math.abs(Math.sin(ph))*5} look={[0,.5]} cheeks/></Stage>};
export const sink=()=>{const{f,p,ev,frames:FR}=useSc();const F=FR;const h=clamp((p-ev.hole)/.1),sk=eio((p-ev.hole-.06)/(ev.gone-ev.hole-.06)),gone=p>ev.gone,cl=clamp((p-ev.gone)/.08);
return <Stage cam={[[0,...foc(540,1050,1.7)],[ev.hole,...foc(540,1150,1.3)],[1,...foc(540,1350,1.4)]]} dark={.1}><BgCorr x={0}/><ellipse cx="540" cy="1480" rx={190*h*(1-cl)} ry={44*h*(1-cl)} fill="#1a1520" stroke="#3a3040" strokeWidth="5"/><clipPath id="skclip"><rect x="0" y="0" width="1080" height="1482"/></clipPath><g clipPath="url(#skclip)"><Person x={540} y={GY+40+sk*330} s={H} outfit="towel" bag={false} mood={p<ev.oath?'cry':(p<ev.hole?'cry':'defeat')} arms={p<ev.hole?{r:[-5,150],l:[10,10]}:undefined} sweat={p<ev.hole?2:0} cheeks/></g>{gone&&<X.Puff x={540} y={1470} t0={ev.gone*F} r={90}/>}{p>ev.hole&&p<ev.gone&&<X.Ring x={540} y={1478} loop={30} n={2} max={200} col="#3a3040" w={8}/>}</Stage>};
export const nick=()=>{const{f,p,ev,frames:FR}=useSc();const F=FR,fz=ev.frz*F;const pt=p>ev.point,pop=clamp((p-ev.point)/.05);const fade=clamp((p-ev.fade)/(1-ev.fade));
return <Stage cam={[[0,...foc(540,1100,1)],[ev.frz-.02,...foc(540,1100,1.1)],[ev.frz,...foc(540,1080,2.3)],[1,...foc(540,1060,2.5)]]} post={<rect width="1080" height="1920" fill="#000" opacity={fade}/>}><Freeze frame={Math.min(f,Math.floor(fz))}><BgSchool/>{[[170,1,0],[340,0,1],[760,3,2],[920,2,3]].map(([x,k,i])=><Person key={i} x={x} y={GY+70+i%2*30} s={1.5} {...K(k)} bag={false} flip={x>540} mood={pt?'laugh':'happy'} seed={i} tilt={pt?jit(f,3,i):0} arms={pt?(x<540?{r:[-90-pop*0,-5],l:[10,10]}:{l:[90,5],r:[-10,-10]}):undefined}/>)}<Person x={540} y={GY+60} s={H*1.12} mood="awkward" sweat={3} cheeks arms={{r:[-12,-10],l:[12,10]}}/>{[0,1,2,3].map(i=><X.Fly key={i} cx={540} cy={1080} r={150+i*20} sd={i}/>)}<X.Stink x={440} y={1020} s={1.3}/><X.Stink x={650} y={1020} s={1.3}/>{pt&&<X.Star x={300} y={800} r={70} t={pop} col={C.gold}/>}</Freeze></Stage>};
'''
FILES["Video.jsx"] = r'''
import React from 'react';
import {Sequence,AbsoluteFill} from 'remotion';
import TL from './timeline.json';
import {ScCtx} from './lib';
import * as S from './scenes';
export const Video=()=><AbsoluteFill style={{background:'#000'}}>{TL.scenes.map(sc=>{const Comp=S[sc.id];return <Sequence key={sc.id} from={sc.start} durationInFrames={sc.frames}><ScCtx.Provider value={sc}><Comp/></ScCtx.Provider></Sequence>})}</AbsoluteFill>;
'''
FILES["Root.jsx"] = r'''
import React from 'react';
import {Composition} from 'remotion';
import {Video} from './Video';
import TL from './timeline.json';
export const Root=()=><Composition id="Harun" component={Video} durationInFrames={TL.totalFrames} fps={60} width={1080} height={1920}/>;
'''
FILES["index.jsx"] = r'''
import {registerRoot} from 'remotion';
import {Root} from './Root';
registerRoot(Root);
'''

# ------------------------------------------------------------------ helpers
T0 = time.time()
def say(msg): print(msg, flush=True)
def step(n, tot, msg): say(f"\n[{n}/{tot}] {msg}   (elapsed {fmt(time.time()-T0)})")
def fmt(s): s=int(s); return f"{s//3600:d}:{s%3600//60:02d}:{s%60:02d}"
def bar(frac, w=30): k=int(max(0,min(1,frac))*w); return "["+"#"*k+"-"*(w-k)+f"] {frac*100:5.1f}%"
def run(cmd, cwd=None, quiet=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=quiet, text=True, encoding="utf-8", errors="replace")
    if r.returncode: sys.exit(f"\nCommand failed: {' '.join(map(str,cmd))}\n{(r.stderr or '')[-1500:]}{(r.stdout or '')[-800:]}")
    return r.stdout or ""
def need(exe):
    p = shutil.which(exe)
    if not p: sys.exit(f"'{exe}' not found on PATH. Install it first (Node.js 18+ / FFmpeg).")
    return p
def probe_dur(path):
    return float(run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",path]).strip())

# ------------------------------------------------------------------ timeline (single source of truth)
def build_timeline(audio):
    D = probe_dur(audio); k = D/REF_DUR
    if abs(k-1) > .002: say(f"   note: audio is {D:.2f}s (reference {REF_DUR:.2f}s) -> scene times rescaled x{k:.4f}")
    total = int(math.ceil(D*FPS)); scenes=[]; a=0.0
    for i,(sid,b,mu,ev,sfx) in enumerate(SCN):
        b2=b*k; s=round(a*FPS); e=total if i==len(SCN)-1 else round(b2*FPS)
        scenes.append(dict(id=sid,a=a,b=b2,start=s,frames=e-s,mu=mu,ev=ev,sfx=[list(x) for x in sfx])); a=b2
    return dict(fps=FPS,duration=D,totalFrames=total,scenes=scenes)

# ------------------------------------------------------------------ SFX / music synthesis (numpy only)
RNG = np.random.default_rng(7)
def N(d): return max(1,int(d*SR))
def tt(d): return np.arange(N(d))/SR
def dec(d,k=8,att=.004): t=tt(d); return np.exp(-k*t/d)*np.minimum(1,t/att)
def bp(x,lo,hi):
    X=np.fft.rfft(x); fr=np.fft.rfftfreq(len(x),1/SR); X[(fr<lo)|(fr>hi)]=0; return np.fft.irfft(X,len(x))
def nz(d): return RNG.standard_normal(N(d))
def gl(f0,f1,d,w='sin',c=1.):
    t=tt(d); f=f0+(f1-f0)*(t/d)**c; p=2*np.pi*np.cumsum(f)/SR
    return np.sin(p) if w=='sin' else (2*((p/(2*np.pi))%1)-1 if w=='saw' else np.sign(np.sin(p)))
def ov(*a):
    n=max(len(x) for x in a); o=np.zeros(n)
    for x in a: o[:len(x)]+=x
    return o
def at(arr,t,x): i=N(t); arr[i:i+len(x)]+=x[:max(0,len(arr)-i)]
def sw(d): return np.sin(np.pi*np.clip(tt(d)/d,0,1))
def smooth(d,w=3000): return np.convolve(RNG.random(N(d)),np.ones(w)/w,'same')
def S_birds(d):
    o=np.zeros(N(d)+N(.2))
    for _ in range(max(2,int(d*3))):
        f=RNG.uniform(2800,4600); at(o,RNG.uniform(0,max(.01,d-.1)),gl(f,f*RNG.uniform(.8,1.3),.09)*dec(.09,5)*(1+.5*np.sin(2*np.pi*40*tt(.09))))
    return o[:N(d)]*.5
def S_bell(d):
    o=np.zeros(N(1.9))
    for s in (0,.5,1.0):
        t=tt(.9); at(o,s,sum(a*np.sin(2*np.pi*880*m*t) for m,a in ((1,1),(2.76,.6),(5.4,.35),(8.9,.2)))*np.exp(-4*t))
    return o*.5
def S_alarm(d):
    t=tt(d); g=(((t*8)%2)<1)&((t%1.0)<.62); return (np.sin(2*np.pi*2200*t)+.4*np.sin(2*np.pi*4400*t))*g*.5
def S_murmur(d): return bp(nz(d),200,1500)*(.4+smooth(d,4000)*2)*np.minimum(1,tt(d)*4)
def S_laugh(d):
    t=tt(d); m=np.clip(np.sin(2*np.pi*6.5*t+3*np.sin(2*np.pi*.7*t)),0,1)**1.5; return bp(nz(d),300,3200)*(.25+m)*np.minimum(1,t*3)*np.minimum(1,(d-t)*3)
def S_steps(d):
    o=np.zeros(N(d)+N(.1)); t=0
    while t<d: at(o,t,ov(bp(nz(.06),600,4500)*dec(.06,30)*RNG.uniform(.6,1),.6*gl(90,60,.08)*dec(.08,12))); t+=.17
    return o[:N(d)]
def S_horn(d):
    o=np.zeros(N(.9))
    for s in (0,.38): at(o,s,(gl(440,440,.25,'sq')+gl(554,554,.25,'sq'))*.3*dec(.25,2))
    return o
def S_snore(d):
    t=tt(d); b=np.sin(np.pi*((t/1.25)%1))**2; return (bp(gl(62,62,d,'saw'),40,260)*1.2+bp(nz(d),80,500)*.5)*b
def S_bus(d):
    t=tt(d); return ov(.5*gl(55,55,d,'saw'),.25*gl(83,83,d,'saw'),bp(nz(d),40,500)*.6)*(1+.25*np.sin(2*np.pi*12*t))*np.minimum(1,t*5)*np.minimum(1,(d-t)*4)
def S_gurgle(d):
    t=tt(d); return (bp(nz(d),60,420)*smooth(d,2500)*9+.5*gl(95,55,d)*smooth(d,6000)*6)*np.minimum(1,t*10)*np.minimum(1,(d-t)*10)
def S_heart(d):
    o=np.zeros(N(d)+N(.5)); t=0
    while t<d: at(o,t,gl(75,45,.14)*dec(.14,14)); at(o,t+.17,.6*gl(70,42,.14)*dec(.14,14)); t+=.62
    return o[:N(d)]*1.2
def S_chalk(d):
    o=np.zeros(N(d)+N(.1)); t=0
    while t<d: at(o,t,bp(nz(.07),3000,9000)*dec(.07,20)*.5); t+=RNG.uniform(.08,.16)
    return o[:N(d)]
def S_buzz(d):
    t=tt(d); f=190+35*np.sin(2*np.pi*7*t)+20*smooth(d,5000)*10; p=2*np.pi*np.cumsum(f)/SR
    return bp(2*((p/(2*np.pi))%1)-1,140,1800)*(.5+.5*np.sin(2*np.pi*3.1*t))*np.minimum(1,t*6)*np.minimum(1,(d-t)*6)*.7
def S_sadtb(d):
    o=np.zeros(N(3.0)); t=0
    for f,l in ((233,.5),(220,.5),(208,.5),(196,1.3)):
        n=gl(f,f*(.97 if l>1 else 1),l,'saw')*(1+(.06*np.sin(2*np.pi*5.5*tt(l)) if l>1 else 0))*np.minimum(1,tt(l)/.04)*np.minimum(1,(l-tt(l))/.12)
        at(o,t,bp(n,80,1700)); t+=l+.02
    return o*.6
def S_sparkle(d):
    o=np.zeros(N(.7))
    for i,f in enumerate((1319,1568,1976,2637)): at(o,i*.06,np.sin(2*np.pi*f*tt(.35))*dec(.35,9)*.4)
    return o
def S_horn_(d): return S_horn(d)
SND = {
 'pop':lambda d:.9*gl(700,180,.12)*dec(.12,28),
 'boing':lambda d:.8*gl(200,480,.55)*(1+.35*np.sin(2*np.pi*16*tt(.55)))*dec(.55,5),
 'bonk':lambda d:(.7*gl(520,260,.14)+.3*bp(nz(.14),800,3000))*dec(.14,22),
 'thud':lambda d:(gl(130,42,.35)+.35*bp(nz(.35),30,400))*dec(.35,9),
 'splat':lambda d:(.9*bp(nz(.4),150,2600)*(1+.6*np.sin(2*np.pi*34*tt(.4)))+.6*gl(260,70,.4))*dec(.4,7),
 'squish':lambda d:bp(nz(.3),200,1800)*dec(.3,10)*(1+.5*np.sin(2*np.pi*40*tt(.3))),
 'plop':lambda d:gl(420,110,.25)*dec(.25,12),
 'whoosh':lambda d:bp(nz(.5),300,5500)*sw(.5)**2,
 'drip':lambda d:.8*gl(1500,650,.09)*dec(.09,45),
 'squeak':lambda d:.5*gl(1800,2600,.1)*dec(.1,18),
 'brake':lambda d:.5*bp(nz(.6),2000,6500)*dec(.6,3)+.3*gl(3200,1800,.6)*dec(.6,3),
 'creak':lambda d:.35*bp(gl(300,520,.5,'saw'),100,1200)*(1+.5*np.sin(2*np.pi*24*tt(.5)))*dec(.5,3),
 'crack':lambda d:bp(nz(.25),1000,9000)*dec(.25,18)+.7*gl(240,60,.25)*dec(.25,10),
 'scratch':lambda d:.6*gl(1400,300,.45,'saw')*dec(.45,2)+.4*bp(nz(.45),800,6000)*dec(.45,2),
 'flush':lambda d:.8*bp(nz(.9),300,3000)*sw(.9)+.3*bp(nz(.9),60,300)*sw(.9),
 'splash':lambda d:ov(bp(nz(.7),600,8000)*dec(.7,5),.4*gl(900,300,.5)*dec(.5,8)),
 'slide':lambda d:.8*gl(1900,240,.8)*dec(.8,1.6),
 'hole':lambda d:ov(.8*gl(1000,110,1.2)*dec(1.2,2.5),.4*bp(nz(1.2),40,300)*dec(1.2,2)),
 'rumble':lambda d:3*bp(nz(d),30,160)*sw(d),
 'yawn':lambda d:.5*gl(260,120,.9)*sw(.9)**.5+.2*bp(nz(.9),200,900)*sw(.9),
 'sting':lambda d:bp(ov(gl(110,105,1.4,'saw'),gl(116,114,1.4,'saw'),gl(165,160,1.4,'saw'),.5*gl(880,870,1.4)*(1+.5*np.sin(2*np.pi*9*tt(1.4)))),60,2500)*dec(1.4,3),
 'birds':S_birds,'bell':S_bell,'alarm':S_alarm,'murmur':S_murmur,'laugh':S_laugh,'steps':S_steps,'horn':S_horn,'snore':S_snore,
 'bus':S_bus,'gurgle':S_gurgle,'heart':S_heart,'chalk':S_chalk,'buzz':S_buzz,'sadtb':S_sadtb,'sparkle':S_sparkle,
}
def music(mood,d,seed):
    r=np.random.default_rng(seed); o=np.zeros(N(d)+N(2)); t=0
    if mood=='fun':
        sc=[262,294,330,392,440,523,588]; b=60/132/2; i=0
        while t<d:
            f=sc[r.integers(0,len(sc))]; tn=tt(.5); at(o,t,(np.sin(2*np.pi*f*tn)+.3*np.sin(4*np.pi*f*tn))*dec(.5,7)*.5)
            if i%2==0: at(o,t,gl(131,128,.3)*dec(.3,6)*.7)
            t+=b; i+=1
    elif mood=='tense':
        o[:N(d)]+=bp(gl(55,55,d,'saw'),40,200)*.5*(1+.3*np.sin(2*np.pi*.5*tt(d)))
        while t<d: at(o,t,bp(nz(.04),2000,5000)*dec(.04,25)*.3); t+=.5
    elif mood=='sad':
        for f in (220,262,330,262):
            if t>=d: break
            tn=tt(1.6); at(o,t,np.sin(2*np.pi*f*tn)*(1+.08*np.sin(2*np.pi*5*tn))*sw(1.6)**.6*.45); t+=1.3
    x=o[:N(d)]; fade=np.minimum(1,np.minimum(tt(d),d-tt(d))/.15); return x*fade
def wav_write(path,x):
    x=np.clip(x,-1,1); s=(np.stack([x,x],1)*32767).astype('<i2')
    with wave.open(path,'wb') as w: w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(s.tobytes())
def build_audio(tl, work, audio):
    n=N(tl['duration'])+SR; sfx=np.zeros(n); mus=np.zeros(n); cnt=0
    for si,sc in enumerate(tl['scenes']):
        d=sc['b']-sc['a']
        if sc['mu']: seg=music(sc['mu'],d,si+11); i=N(sc['a']); mus[i:i+len(seg)]+=seg[:max(0,n-i)]
        for fr,name,g,*dd in sc['sfx']:
            dur=dd[0] if dd else 1.0
            x=SND[name](dur); pk=np.max(np.abs(x))+1e-9; at(sfx,sc['a']+fr*d,x/pk*g); cnt+=1
        say(f"   audio  scene {si+1:2d}/{len(tl['scenes'])} {sc['id']:<10} {bar((si+1)/len(tl['scenes']),20)}")
    sfx/=max(1,np.max(np.abs(sfx))); mus/=max(1,np.max(np.abs(mus)))
    wav_write(os.path.join(work,'sfx.wav'),sfx); wav_write(os.path.join(work,'music.wav'),mus)
    flt=("[0:a]aformat=sample_rates=44100:channel_layouts=stereo,loudnorm=I=-14:TP=-1.5:LRA=7,asplit=2[v1][v2];"
         "[1:a]volume=0.34[s];[2:a]volume=0.14[m];[s][m]amix=inputs=2:normalize=0:duration=longest[bed];"
         "[bed][v1]sidechaincompress=threshold=0.02:ratio=10:attack=5:release=350:makeup=1[duck];"
         "[v2][duck]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.95[out]")
    mix=os.path.join(work,'mix.wav')
    run(["ffmpeg","-y","-v","error","-i",audio,"-i",os.path.join(work,'sfx.wav'),"-i",os.path.join(work,'music.wav'),"-filter_complex",flt,"-map","[out]","-t",f"{tl['duration']:.3f}","-ar","44100",mix])
    say(f"   {cnt} sound effects placed; voice is loudness-normalised and SFX/music are ducked under it")
    return mix

# ------------------------------------------------------------------ project / render / assemble
def write_project(proj, tl):
    os.makedirs(os.path.join(proj,'src'),exist_ok=True)
    for name,txt in FILES.items():
        p=os.path.join(proj,name if name in('package.json','render.js') else os.path.join('src',name))
        if name=='package.json' and os.path.exists(p): continue
        open(p,'w',encoding='utf-8',newline='\n').write(txt.lstrip('\n'))
    open(os.path.join(proj,'src','timeline.json'),'w').write(json.dumps(tl))
    h=hashlib.md5((json.dumps(tl,sort_keys=True)+''.join(FILES[k] for k in sorted(FILES))).encode()).hexdigest()
    return h
def npm_setup(proj, npm):
    nm=os.path.join(proj,'node_modules','remotion','package.json')
    if os.path.exists(nm): say("   dependencies already installed"); return
    say("   npm install (first run only, a few minutes) ...")
    run([npm,"install","--save-exact","--no-audit","--no-fund","remotion@4","@remotion/cli@4","@remotion/bundler@4","@remotion/renderer@4","react@18","react-dom@18"],cwd=proj,quiet=False)
    vs={p:json.load(open(os.path.join(proj,'node_modules',*p.split('/'),'package.json')))['version'] for p in ('remotion','@remotion/bundler','@remotion/renderer','@remotion/cli')}
    if len(set(vs.values()))>1:
        v=vs['remotion']; say(f"   aligning Remotion packages to {v}")
        run([npm,"install","--save-exact","--no-audit","--no-fund",*(f"{p}@{v}" for p in ('remotion','@remotion/bundler','@remotion/renderer','@remotion/cli'))],cwd=proj,quiet=False)
def render(proj, node, chunks_dir, tl, conc):
    n=math.ceil(tl['totalFrames']/CHUNK); total=tl['totalFrames']; cum=0; t1=time.time(); fresh=0; cur=''
    pr=subprocess.Popen([node,"render.js","video",str(CHUNK),str(conc),chunks_dir],cwd=proj,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace")
    for line in pr.stdout:
        line=line.strip()
        if not line.startswith('{'):
            if line: say("   "+line[:200])
            continue
        o=json.loads(line); ev=o['ev']
        if ev=='bundle': print(f"\r   bundling scenes {o['p']:3d}%",end='',flush=True)
        elif ev=='skip': cum+=o['frames']; say(f"   chunk {o['i']+1:2d}/{n} already rendered - skipped")
        elif ev=='prog':
            done=cum+o['done']; el=time.time()-t1; sp=(fresh+o['done'])/el if el>1 else 0; eta=(total-done)/sp if sp else 0
            print(f"\r   chunk {o['i']+1:2d}/{n} {bar(o['done']/o['total'],18)} | video {bar(done/total,24)} | {sp:4.1f} fps | ETA {fmt(eta)}   ",end='',flush=True)
        elif ev=='done': cum+=o['frames']; fresh+=o['frames']; print(); say(f"   chunk {o['i']+1}/{n} saved  ({cum}/{total} frames, elapsed {fmt(time.time()-T0)})")
    if pr.wait(): sys.exit("\nRender failed (see messages above). Fix the cause and re-run - finished chunks are kept.")
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--dir',default=DEFAULT_DIR); ap.add_argument('--still',type=int); ap.add_argument('--audio-only',action='store_true'); ap.add_argument('--fresh',action='store_true'); ap.add_argument('--keep-chunks',action='store_true'); ap.add_argument('--conc',type=int,default=max(1,(os.cpu_count() or 4)//2))
    a=ap.parse_args(); out=a.dir; audio=os.path.join(out,AUDIO_NAME); TOT=7
    step(1,TOT,"Checking tools and narration")
    node,npm,ff=need('node'),need('npm'),need('ffmpeg'); need('ffprobe')
    if not os.path.exists(audio): sys.exit(f"Narration not found: {audio}")
    say(f"   node {run([node,'-v']).strip()} | ffmpeg ok | narration {probe_dur(audio):.2f}s | output folder {out}")
    proj=os.path.join(out,'harun_project'); work=os.path.join(proj,'work'); chunks=os.path.join(work,'chunks'); os.makedirs(chunks,exist_ok=True)
    step(2,TOT,"Building timeline from the narration (scene cuts, camera and SFX share it)")
    tl=build_timeline(audio); say(f"   {len(tl['scenes'])} scenes, {tl['totalFrames']} frames @ {FPS} fps ({tl['duration']:.2f}s)")
    for s in tl['scenes']: say(f"   {s['id']:<10} {s['a']:6.2f}s -> {s['b']:6.2f}s  frames {s['start']:5d}-{s['start']+s['frames']-1:5d}")
    step(3,TOT,"Writing Remotion project"); h=write_project(proj,tl)
    hf=os.path.join(work,'build.hash')
    if a.keep_chunks and not a.fresh:
        open(hf,'w').write(h); say('   --keep-chunks: existing rendered chunks kept')
    elif a.fresh or not os.path.exists(hf) or open(hf).read()!=h:
        old=[f for f in os.listdir(chunks)]
        if old: say(f"   source/timeline changed or --fresh: removing {len(old)} old chunk files")
        for f in old: os.remove(os.path.join(chunks,f))
        open(hf,'w').write(h)
    step(4,TOT,"Installing Remotion (npm)"); npm_setup(proj,npm)
    if a.still is not None:
        o=os.path.join(out,f"still_{a.still}.png"); step(5,TOT,f"Rendering still frame {a.still}")
        subprocess.run([node,"render.js","still",str(a.still),o],cwd=proj,check=True); say(f"   saved {o}"); return
    step(5,TOT,"Synthesising sound effects + music and mixing under the voice"); mix=build_audio(tl,work,audio)
    if a.audio_only: say(f"   audio mix: {mix}"); return
    step(6,TOT,f"Rendering video in {math.ceil(tl['totalFrames']/CHUNK)} resumable chunks ({a.conc} parallel tabs)"); render(proj,node,chunks,tl,a.conc)
    step(7,TOT,"Joining chunks and muxing audio")
    parts=sorted(f for f in os.listdir(chunks) if f.endswith('.mp4') and not f.endswith('.part.mp4'))
    lst=os.path.join(work,'list.txt'); open(lst,'w').write(''.join("file '"+os.path.join(chunks,f).replace('\\','/').replace("'","'\\''")+"'\n" for f in parts))
    vid=os.path.join(work,'video_only.mp4'); run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",lst,"-c","copy",vid])
    final=os.path.join(out,'Harun_Final.mp4')
    run(["ffmpeg","-y","-v","error","-i",vid,"-i",mix,"-map","0:v:0","-map","1:a:0","-c:v","copy","-c:a","aac","-b:a","320k","-t",f"{tl['totalFrames']/FPS:.4f}","-movflags","+faststart",final])
    say(f"\nDONE  {final}\n   video {probe_dur(vid):.3f}s | audio {probe_dur(mix):.3f}s | 1080x1920 @ {FPS} fps | total time {fmt(time.time()-T0)}")
if __name__=="__main__": main()
