/** Reversible VAD response while recognition decides whether speech is playback echo. */
export class PlaybackDucker {
 private active=false
 private ducked=false
 private blocked=false
 private onset:ReturnType<typeof setTimeout>|undefined
 private release:ReturnType<typeof setTimeout>|undefined
 private limit:ReturnType<typeof setTimeout>|undefined
 private apply:(ducked:boolean)=>void
 constructor(apply:(ducked:boolean)=>void){this.apply=apply}

 private volume(ducked:boolean){
  if(this.ducked===ducked)return
  this.ducked=ducked
  this.apply(ducked)
 }
 activity(active:boolean){
  this.active=active
  clearTimeout(this.release);this.release=undefined
  if(active){
   if(this.ducked||this.blocked||this.onset)return
   this.onset=setTimeout(()=>{
    this.onset=undefined
    this.volume(true)
    this.limit=setTimeout(()=>this.reject(),1200)
   },100)
  }else{
   clearTimeout(this.onset);this.onset=undefined
   if(this.ducked||this.blocked)this.release=setTimeout(()=>{
    this.release=undefined;this.blocked=false
    clearTimeout(this.limit);this.limit=undefined
    this.volume(false)
   },250)
  }
 }
 reject(){
  clearTimeout(this.onset);this.onset=undefined
  clearTimeout(this.limit);this.limit=undefined
  this.blocked=true
  this.volume(false)
  if(!this.active)this.activity(false)
 }
 reset(){
  clearTimeout(this.onset);this.onset=undefined
  clearTimeout(this.release);this.release=undefined
  clearTimeout(this.limit);this.limit=undefined
  this.active=this.blocked=false
  this.volume(false)
 }
}
