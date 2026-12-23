// Portable variant of Robotics-Sim/dual_arm/trace.cpp. One scene per library.
// The caller owns contiguous buffers until finish(). Coordinates are Z-up.
#include <embree3/rtcore.h>
#include <cmath>
#include <algorithm>
#include <vector>
#include <thread>
#include <atomic>
#include <cstdint>
#include <cstdio>
using namespace std;
RTC_NAMESPACE_USE
struct V {
 float x,y,z;
 V operator+(V a)const{return{x+a.x,y+a.y,z+a.z};}
 V operator-(V a)const{return{x-a.x,y-a.y,z-a.z};}
 V operator*(float a)const{return{x*a,y*a,z*a};}
 V operator*(V a)const{return{x*a.x,y*a.y,z*a.z};}
 float dot(V a)const{return x*a.x+y*a.y+z*a.z;}
 V unit()const{return *this*(1.f/sqrtf(max(1e-15f,dot(*this))));}
 V cross(V a)const{return{y*a.z-z*a.y,z*a.x-x*a.z,x*a.y-y*a.x};}
};
struct Mat{V color;float metal,rough;V emission;float normalScale,occlusion;};
struct Tri{int a,b,c;};
struct UV{float u,v;};
struct Map {
 const uint8_t *data;
 int w,h,wrapS,wrapT;
 static int wrap(int i,int n,int mode){
  if(mode==33071)return clamp(i,0,n-1);
  int period=mode==33648?2*n:n;
  i=(i%period+period)%period;
  return i<n?i:period-1-i;
 }
 V pixel(int x,int y,bool srgb) const {
  auto p=data+3*(size_t(wrap(y,h,wrapT))*w+wrap(x,w,wrapS));
  auto linear=[&](float c){
   c/=255.f;
   return !srgb?c:(c<=.04045f?c/12.92f:powf((c+.055f)/1.055f,2.4f));
  };
  return {linear(p[0]),linear(p[1]),linear(p[2])};
 }
 V sample(float u,float v,bool srgb=false) const {
  float x=u*w-.5f,y=v*h-.5f;
  int i=int(floorf(x)),j=int(floorf(y));
  float a=x-i,b=y-j;
  return (pixel(i,j,srgb)*(1-a)+pixel(i+1,j,srgb)*a)*(1-b)
        +(pixel(i,j+1,srgb)*(1-a)+pixel(i+1,j+1,srgb)*a)*b;
 }
};
struct Obj{V *P,*N;Tri *F;UV *uv;Mat mat;Map *maps;};
static RTCDevice dev;
static RTCScene sc;
static vector<Obj> objs;
static constexpr V one{1,1,1},up{0,0,1};
static float sat(float x){return min(1.f,max(0.f,x));}
static float sq(float x){return x*x;}
static float smooth(float x){x=sat(x);return x*x*(3-2*x);}
static float peak(float x,float a){return 1.f/sq(1.f+a*(1.f-sat(x)));}
static inline float rng(uint32_t &s){s^=s<<13;s^=s>>17;s^=s<<5;return (s>>8)*5.960464477539063e-8f;}
static inline RTCRay ray(V o,V d,float far){
 return RTCRay{o.x,o.y,o.z,.075f,d.x,d.y,d.z,0,far,0xffffffff,0,0};
}
static inline bool blocked(V o,V d,float dist,RTCIntersectContext &ctx){
 auto r=ray(o,d,dist); rtcOccluded1(sc,&ctx,&r);return r.tfar<0;
}
static float tone(float x){
 x=max(0.f,x);x=x<.78f?x:.78f+.22f*(1.f-1.f/(1+4.54545f*(x-.78f)));
 return sat(x<=.0031308f?12.92f*x:1.055f*powf(x,.416666667f)-.055f);
}
extern "C" int init(){
 dev=rtcNewDevice(nullptr);
 if(!dev)return -1;
 sc=rtcNewScene(dev);
 return sc?0:-1;
}
extern "C" void finish(){
 if(sc)rtcReleaseScene(sc);
 if(dev)rtcReleaseDevice(dev);
 sc=nullptr;dev=nullptr;objs.clear();
}
extern "C" int add(V *p,V *n,int nv,Tri* f,int nf,UV *uv,Mat* m,Map* maps){
 auto g=rtcNewGeometry(dev,RTC_GEOMETRY_TYPE_TRIANGLE);
 if(!g)return -1;
 rtcSetSharedGeometryBuffer(g,RTC_BUFFER_TYPE_VERTEX,0,RTC_FORMAT_FLOAT3,p,0,sizeof(V),nv);
 rtcSetSharedGeometryBuffer(g,RTC_BUFFER_TYPE_INDEX,0,RTC_FORMAT_UINT3,f,0,sizeof(Tri),nf);
 rtcCommitGeometry(g);auto id=rtcAttachGeometry(sc,g);rtcReleaseGeometry(g);
 if(id==RTC_INVALID_GEOMETRY_ID || rtcGetDeviceError(dev)!=RTC_ERROR_NONE)return -1;
 objs.resize(id+1); objs[id]={p,n,f,uv,*m,maps};
 return 0;
}
extern "C" int commit(){rtcCommitScene(sc);return rtcGetDeviceError(dev);}
extern "C" void render(int w,int h,float* camera,uint8_t *out,int samples,int rays,int backdrop){
 V org={camera[0],camera[1],camera[2]},right={camera[3],camera[4],camera[5]},down={camera[6],camera[7],camera[8]},look={camera[9],camera[10],camera[11]};
 float fx=camera[12],fy=camera[13],cx=camera[14],cy=camera[15],k=camera[16];
 atomic_int row{0};
 const V key=V{-.58,-.66,.96}.unit(),fill=V{.75,-.6,.32}.unit(),rim=V{.3,1,.84}.unit();
 auto worker=[&](){
  RTCIntersectContext ctx;rtcInitIntersectContext(&ctx);
  while(true){
   int y=row++;if(y>=h)break;
   for(int x=0;x<w;x++){
    int offset=4*(x+w*y);uint32_t seed=1231+offset*73856093u; rng(seed);
    V C={};int count=0;
    for(int s=0;s<samples;s++){
     float u=(x+(s+.5f)/samples-cx)/fx,v=(y+((s*(samples-1LL))%samples+.5f)/samples-cy)/fy;
     float rr=k*(u*u+v*v),rad=1;
     for(int i=0;i<5 && k!=0;i++)rad=1/(1+rr*rad*rad);
     V d=(look+right*(u*rad)+down*(v*rad)).unit();
     RTCRayHit rh{}; rh.ray=ray(org,d,2e5f);rh.hit.geomID=RTC_INVALID_GEOMETRY_ID;
     rtcIntersect1(sc,&ctx,&rh);
     if(rh.hit.geomID==RTC_INVALID_GEOMETRY_ID){
      if(!backdrop)continue;
      float off=(x-w*.5f)/w,bgy=float(y)/h;
      float gradient=.73f+.12f*bgy-.11f*(off*off+.8f*sq(bgy-.55f));
      V floorTint={.924f,.955f,1.f};
      C=C+floorTint*gradient;count++;continue;
     }
     count++;
     V p=org+d*rh.ray.tfar;const auto& ob=objs[rh.hit.geomID];Tri t=ob.F[rh.hit.primID];
     V n=(ob.N[t.a]*(1-rh.hit.u-rh.hit.v)+ob.N[t.b]*rh.hit.u+ob.N[t.c]*rh.hit.v).unit();
     V ng=V{rh.hit.Ng_x,rh.hit.Ng_y,rh.hit.Ng_z}.unit();
     if(ng.dot(d)>0)ng=ng*(-1);
     if(n.dot(ng)<0)n=n*(-1);
     Mat m=ob.mat;
     float occ=1;
     if(ob.uv){
      UV a=ob.uv[t.a],b=ob.uv[t.b],c=ob.uv[t.c];
      float u=a.u+rh.hit.u*(b.u-a.u)+rh.hit.v*(c.u-a.u);
      float v=a.v+rh.hit.u*(b.v-a.v)+rh.hit.v*(c.v-a.v);
      const auto& maps=ob.maps;
      if(maps[0].data)m.color=m.color*maps[0].sample(u,v,true);
      if(maps[1].data){
       V mr=maps[1].sample(u,v);
       m.metal*=mr.z;m.rough*=mr.y;
      }
      if(maps[2].data){
       // Derive a per-triangle tangent frame, including mirrored UV islands.
       V e=ob.P[t.b]-ob.P[t.a],f=ob.P[t.c]-ob.P[t.a];
       float det=(b.u-a.u)*(c.v-a.v)-(b.v-a.v)*(c.u-a.u);
       if(abs(det)>1.e-15f){
        V tangent=(e*(c.v-a.v)-f*(b.v-a.v))*(det>0?1.f:-1.f);
        tangent=(tangent-n*n.dot(tangent)).unit();
        V bitangent=n.cross(tangent);
        V dv=(f*(b.u-a.u)-e*(c.u-a.u))*(det>0?1.f:-1.f);
        if(bitangent.dot(dv)<0)bitangent=bitangent*(-1);
        V tex=maps[2].sample(u,v)*2-one;
        n=(tangent*(tex.x*m.normalScale)+bitangent*(tex.y*m.normalScale)+n*tex.z).unit();
       }
      }
      if(maps[3].data)occ=1-m.occlusion*(1-maps[3].sample(u,v).x);
     }
     float ao=0,vis=0;
     V origin=p+ng*.10f;V tx=(abs(n.z)>.96f?V{1,0,0}:up).cross(n).unit(),ty=n.cross(tx);
     float jitter=rng(seed), az=rng(seed);
     for(int i=0;i<rays;i++){
      float z=(i+jitter)/rays,phi=6.2831853f*(i*.61803399f+az);
      float a=cosf(phi)*sqrtf(z),b=sinf(phi)*sqrtf(z);
      V q=(tx*a+ty*b+n*sqrtf(1-z));
      if(q.dot(ng)>.0f&&!blocked(origin,q,30+270*sq(rng(seed)),ctx))ao++;
      if(n.dot(key)>.0f&&!blocked(origin,key+V{.44f*a,.44f*b,.12f*(a+b)},4000,ctx))vis++;
     }
     ao/=rays;vis/=rays;
     float nl=max(0.f,n.dot(key)), nf=max(0.f,n.dot(fill)),nr=max(0.f,n.dot(rim));
     V ambient=(V{.93f,.965f,1.f}*(.345f+.135f*n.z)+V{.85f,.91f,1.f}*(nf*.24f)+V{.88f,.94f,1.f}*(nr*.51f))*(.22f+.78f*ao);
     V dif=ambient*occ+V{1.f,.985f,.96f}*(nl*.63f*(vis*.85f+.15f));
     V refl=d-n*(2*d.dot(n));
     float ex=8.f/max(.08f,sq(m.rough));
     float spec=(peak(refl.dot(key),ex*.41f)*2.55f*vis+peak(refl.dot(fill),ex*.64f)*2.2f*ao+peak(refl.dot(rim),ex*.65f)*4.f*ao);
     float bands=(.065f+.36f*smooth(.52f+1.6f*refl.z)+.72f*peak(refl.dot(key),6)+.95f*peak(refl.dot(rim),5)
           +.74f*smooth((abs(refl.x)-.86f)*10.f)+.45f*smooth((.13f-abs(refl.z+.16f))*10.f));
     float fres=powf(sat(1+d.dot(n)),5.f);
     V illum=m.color*dif*(1-.70f*m.metal)+m.color*((bands+spec*.78f)*m.metal*(ao*.75f+.25f));
     illum=illum+one*((spec*.048f+.012f*bands+.13f*fres)*(1.f-m.metal*.6f)*(.5f+.5f*ao));
     C=C+illum+m.emission;
    }
    if(count>0)C=C*(1.f/count);
    out[offset]=uint8_t(tone(C.x)*255+.5f);out[offset+1]=uint8_t(tone(C.y)*255+.5f);out[offset+2]=uint8_t(tone(C.z)*255+.5f);out[offset+3]=uint8_t(255.f*count/samples+.5f);
   }
  }
 };
 vector<thread> threads;for(int i=0;i<8;i++)threads.emplace_back(worker);for(auto &t:threads)t.join();
}
