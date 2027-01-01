param([Parameter(Mandatory)][int]$ProcessId, [Parameter(Mandatory)][double]$Seconds, [Parameter(Mandatory)][string]$Out, [string]$StopFile = '')
# Records only the sound of one process (Windows process loopback), 48 kHz stereo float, streamed directly to a WAV file.
$ErrorActionPreference = 'Stop'
try {
Add-Type -TypeDefinition @'
using System; using System.IO; using System.Runtime.InteropServices; using System.Threading; using System.Diagnostics;
[ComImport,Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] public interface IOp{ void GetActivateResult(out int hr,[MarshalAs(UnmanagedType.IUnknown)] out object o);}
[ComImport,Guid("41D949AB-9862-444A-80F6-C261334DA5EB"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] public interface IDone{ void ActivateCompleted(IOp op);}
[ComImport,Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] public interface IAgile{}
[ComImport,Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] public interface IClient{
 [PreserveSig] int Initialize(int mode,uint flags,long dur,long per,IntPtr fmt,IntPtr g); [PreserveSig] int GetBufferSize(out uint n); [PreserveSig] int GetStreamLatency(out long l); [PreserveSig] int GetCurrentPadding(out uint n);
 [PreserveSig] int IsFormatSupported(int m,IntPtr f,IntPtr c); [PreserveSig] int GetMixFormat(out IntPtr f); [PreserveSig] int GetDevicePeriod(out long a,out long b); [PreserveSig] int Start(); [PreserveSig] int Stop(); [PreserveSig] int Reset();
 [PreserveSig] int SetEventHandle(IntPtr h); [PreserveSig] int GetService(ref Guid iid,[MarshalAs(UnmanagedType.IUnknown)] out object o);}
[ComImport,Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] public interface ICap{
 [PreserveSig] int GetBuffer(out IntPtr d,out uint n,out uint fl,out ulong dp,out ulong qp); [PreserveSig] int ReleaseBuffer(uint n); [PreserveSig] int GetNextPacketSize(out uint n);}
public class Done:IDone,IAgile{ public ManualResetEvent E=new ManualResetEvent(false); public int Hr; public object O; public void ActivateCompleted(IOp op){ try{op.GetActivateResult(out Hr,out O);}catch(Exception x){Hr=x.HResult;} E.Set(); } }
public static class Ear{
 [DllImport("Mmdevapi.dll",ExactSpelling=true,PreserveSig=true)] static extern int ActivateAudioInterfaceAsync([MarshalAs(UnmanagedType.LPWStr)] string p,ref Guid iid,IntPtr pv,IDone h,out IOp op);
 static void Ck(int hr,string w){ if(hr<0) throw new Exception(w+" 0x"+hr.ToString("X8")); }
 const long MaxWavDataBytes = (long)int.MaxValue - 36;
 public static string Rec(int pid,double sec,string path,string stop){ string r=null; Exception e=null; var t=new Thread(()=>{ try{ r=Run(pid,sec,path,stop);}catch(Exception x){e=x;} }); t.SetApartmentState(ApartmentState.MTA); t.Start(); t.Join(); if(e!=null) throw e; return r; }
 public static string Run(int pid,double sec,string path,string stop){
  IntPtr a=Marshal.AllocHGlobal(12); Marshal.WriteInt32(a,0,1); Marshal.WriteInt32(a,4,pid); Marshal.WriteInt32(a,8,0);
  IntPtr pv=Marshal.AllocHGlobal(24); for(int i=0;i<24;i++) Marshal.WriteByte(pv,i,0); Marshal.WriteInt16(pv,0,65); Marshal.WriteInt32(pv,8,12); Marshal.WriteIntPtr(pv,16,a);
  Guid iid=typeof(IClient).GUID; var d=new Done(); IOp op; Ck(ActivateAudioInterfaceAsync("VAD\\Process_Loopback",ref iid,pv,d,out op),"activate"); if(!d.E.WaitOne(5000)) throw new Exception("activate timeout"); Ck(d.Hr,"activated");
  var c=(IClient)d.O; IntPtr f=Marshal.AllocHGlobal(18); Marshal.WriteInt16(f,0,3); Marshal.WriteInt16(f,2,2); Marshal.WriteInt32(f,4,48000); Marshal.WriteInt32(f,8,384000); Marshal.WriteInt16(f,12,8); Marshal.WriteInt16(f,14,32); Marshal.WriteInt16(f,16,0);
  Ck(c.Initialize(0,unchecked((uint)(0x00020000|0x80000000|0x08000000)),2000000,0,f,IntPtr.Zero),"init"); object o; Guid cg=typeof(ICap).GUID; Ck(c.GetService(ref cg,out o),"service"); var cap=(ICap)o;
  long frames=0; long dataBytes=0; int disc=0; double from=0; double look=0.1;
  using (var fs=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None,65536))
  using (var w=new BinaryWriter(fs)){
   w.Write(0x46464952); w.Write(0); w.Write(0x45564157); w.Write(0x20746d66); w.Write(16); w.Write((short)3); w.Write((short)2); w.Write(48000); w.Write(384000); w.Write((short)8); w.Write((short)32); w.Write(0x61746164); w.Write(0);
   bool started=false;
   try {
    Ck(c.Start(),"start"); started=true; from=(DateTime.UtcNow-new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc)).TotalSeconds; var t=Stopwatch.StartNew();
    while(t.Elapsed.TotalSeconds<sec){
     if(stop.Length>0 && t.Elapsed.TotalSeconds>=look){ look+=0.1; if(File.Exists(stop)) break; }
     uint n; Ck(cap.GetNextPacketSize(out n),"next");
     if(n==0){ Thread.Sleep(5); continue; }
     IntPtr p; uint k,fl; ulong x,y; Ck(cap.GetBuffer(out p,out k,out fl,out x,out y),"buf");
     try {
      long len=(long)k*8;
      if(dataBytes+len>MaxWavDataBytes){ throw new Exception("WAV size limit exceeded"); }
      var b=new byte[len];
      if((fl&2)==0) Marshal.Copy(p,b,0,b.Length);
      if((fl&1)!=0 && frames>0) disc++;
      fs.Write(b,0,b.Length); dataBytes+=len; frames+=k;
     } finally { Ck(cap.ReleaseBuffer(k),"rel"); }
    }
   } finally {
    if(started){ c.Stop(); }
    w.Flush(); fs.Seek(4,SeekOrigin.Begin); w.Write((int)(36+dataBytes)); fs.Seek(40,SeekOrigin.Begin); w.Write((int)dataBytes); w.Flush();
   }
  }
  return frames+" "+disc+" "+from.ToString("F3",System.Globalization.CultureInfo.InvariantCulture); } }
'@
$r = ([Ear]::Rec($ProcessId, $Seconds, $Out, $StopFile)) -split ' '
  @{ ok = $true; frames = [long]$r[0]; gaps = [int]$r[1]; started_at = [double]::Parse($r[2], [Globalization.CultureInfo]::InvariantCulture) } | ConvertTo-Json -Compress
} catch {
  $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }
  @{ ok = $false; error = $e.Message } | ConvertTo-Json -Compress
  exit 1
}
