using System.Globalization;
using System.Text.RegularExpressions;
namespace Printer.Core;

public interface IPrinterTransport : IAsyncDisposable
{
    event Action<string>? LineReceived;
    event Action<Exception>? Failed;
    Task OpenAsync(CancellationToken ct);
    Task WriteAsync(string line, CancellationToken ct);
    string Name { get; }
}
public record Telemetry(double Temperature, double Target, DateTime At);
public record Position(double X, double Y, double Z, double E);

public sealed class LegacySession : IAsyncDisposable
{
    readonly IPrinterTransport transport;
    readonly SemaphoreSlim gate = new(1,1);
    readonly object sync = new();
    Func<string,bool>? expected;
    TaskCompletionSource<string>? pending;
    public bool Faulted { get; private set; }
    public string FaultReason { get; private set; } = "";
    public bool Ready { get; private set; }
    public Telemetry? Temperature { get; private set; }
    public Position? Position { get; private set; }
    public event Action<string>? Log;
    public event Action? Changed;
    public string Name => transport.Name;
    static readonly Regex Temp = new(@"^ok T:([+-]?[\d.]+)\s*/\s*([+-]?[\d.]+)",RegexOptions.Compiled);
    static readonly Regex Pos = new(@"^ok X:([+-]?[\d.]+) Y:([+-]?[\d.]+) Z:([+-]?[\d.]+) E:([+-]?[\d.]+)",RegexOptions.Compiled);
    static double D(string s)=>double.Parse(s,CultureInfo.InvariantCulture);
    public LegacySession(IPrinterTransport t) {transport=t;t.LineReceived+=Receive;t.Failed+=OnFailure;}
    void OnFailure(Exception ex)=>Fault("連線失效："+ex.Message);
    public void Fault(string reason)
    {
        lock(sync) { Faulted=true;FaultReason=reason;pending?.TrySetException(new IOException(reason)); }
        Log?.Invoke("! "+reason);Changed?.Invoke();
    }
    void Receive(string line)
    {
        line=line.Trim();if(line.Length==0)return;Log?.Invoke("← "+line);
        if(line.StartsWith("error",StringComparison.OrdinalIgnoreCase)) {Fault(line);return;}
        try
        {
            var t=Temp.Match(line);
            if(t.Success)
            {
                double measured=D(t.Groups[1].Value),set=D(t.Groups[2].Value);
                if(!double.IsFinite(measured)||!double.IsFinite(set)||measured< -100||measured>300||set<0||set>280)
                {Fault("溫度回覆超出有效範圍，已停止傳送；請現場確認加熱器。");return;}
                Temperature=new(measured,set,DateTime.UtcNow);
            }
            var p=Pos.Match(line);if(p.Success)Position=new(D(p.Groups[1].Value),D(p.Groups[2].Value),D(p.Groups[3].Value),D(p.Groups[4].Value));
            lock(sync) { if(expected?.Invoke(line)==true)pending?.TrySetResult(line); }
            Changed?.Invoke();
        }
        catch(FormatException){Fault("韌體回覆的數值格式不正確。");}
    }
    public async Task ConnectAsync(CancellationToken ct)
    {
        await transport.OpenAsync(ct);
        // New connection may reset an Arduino. Synchronize with a command-specific acknowledgement.
        await SendAsync("M104 S0",ct);
        await SendAsync("M105",ct);
        await SendAsync("M114",ct);
        await SendAsync("M503",ct);
        Ready=true;Changed?.Invoke();
    }
    public async Task<string> SendAsync(string wire, CancellationToken ct=default, TimeSpan? timeout=null)
    {
        var c=Gcode.Parse(wire)??throw new ArgumentException("空指令。");
        if(c.Code is "M109" or "G4" or "M0" or "G21" or "M290")throw new InvalidOperationException("此指令由 App 執行，不能直接傳至舊 FW。");
        await gate.WaitAsync(ct);
        try
        {
            if(Faulted)throw new IOException("連線已停止，請確認機器後重新連線："+FaultReason);
            ct.ThrowIfCancellationRequested();
            var completion=new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            lock(sync) {pending=completion;expected=Matcher(c.Code);}
            Log?.Invoke("→ "+c.Wire);
            // Never abandon an in-flight acknowledgement on Pause/Stop: it could acknowledge the next command.
            try {await transport.WriteAsync(c.Wire,CancellationToken.None);}
            catch(Exception ex){Fault("傳送失敗："+ex.Message);throw;}
            try { return await completion.Task.WaitAsync(timeout??TimeSpan.FromSeconds(c.Code=="G28"?60: c.Code is "G0" or "G1"?120:8)); }
            catch(TimeoutException) {Fault($"{c.Code} 等待完成逾時。已停止傳送，沒有自動重試；請檢查機器／必要時切斷電源。");throw new IOException(FaultReason);}
        }
        finally {lock(sync){pending=null;expected=null;}gate.Release();}
    }
    public static Func<string,bool> Matcher(string code)=>code switch
    {
        "G0" or "G1"=>l=>l=="ok Move" || l.StartsWith("ok Move "),
        "G28"=>l=>l=="ok G28 Done",
        "G90"=>l=>l=="ok G90 XYZ absolute", "G91"=>l=>l=="ok G91 XYZ relative",
        "M82"=>l=>l=="ok M82 E absolute", "M83"=>l=>l=="ok M83 E relative",
        "G92"=>l=>l is "ok G92 E origin reset" or "ok G92 Origin set",
        "M104"=>l=>l.StartsWith("ok Set temperature to "), "M105"=>l=>Temp.IsMatch(l),
        "M114"=>l=>Pos.IsMatch(l), "M503"=>l=>l.StartsWith("Steps/mm E:"),
        "M92"=>l=>l=="ok Steps per mm updated", "M301"=>l=>l.StartsWith("ok Kp:"),
        "M500"=>l=>l=="ok Settings saved", "M84"=>l=>l=="ok Motors disabled",
        "M220"=>l=>l.StartsWith("ok Feedrate scale "), "M221"=>l=>l.StartsWith("ok Flow scale "),
        "M400"=>l=>l=="ok Print Complete",
        _=>throw new InvalidOperationException("未定義此 FW 的回覆格式。")
    };
    public async ValueTask DisposeAsync(){Ready=false;transport.LineReceived-=Receive;transport.Failed-=OnFailure;lock(sync){pending?.TrySetException(new IOException("連線已關閉。"));}await transport.DisposeAsync();}
}

public enum RunState { Idle, Running, PauseRequested, Paused, Stopping, Completed, Stopped, Failed }
public sealed class JobRunner
{
    readonly LegacySession session;
    CancellationTokenSource? stop;
    TaskCompletionSource<bool>? resume;
    bool pauseRequested;
    public RunState State { get; private set; }
    public int Completed { get; private set; }
    public int Total { get; private set; }
    public string Detail {get;private set;}="";
    public bool Active=>State is RunState.Running or RunState.PauseRequested or RunState.Paused or RunState.Stopping;
    public event Action? Changed;
    public JobRunner(LegacySession s)=>session=s;
    void Set(RunState state,string detail){State=state;Detail=detail;Changed?.Invoke();}
    public void Pause(){if(State==RunState.Running){pauseRequested=true;Set(RunState.PauseRequested,"目前指令完成後暫停；加熱維持原設定。");}}
    public void Resume(){if(State==RunState.Paused){pauseRequested=false;resume?.TrySetResult(true);}}
    public void Stop(){if(!Active)return;Set(RunState.Stopping,"等待已送出的指令完成，再關閉加熱。這不是硬體急停。");stop?.Cancel();resume?.TrySetResult(true);}
    async Task PausePoint(CancellationToken ct)
    {
        if(!pauseRequested)return;
        resume=new(TaskCreationOptions.RunContinuationsAsynchronously);Set(RunState.Paused,"已暫停。溫度維持；舊 FW 可能在 3 秒後釋放馬達，恢復前確認位置。");
        await resume.Task.WaitAsync(ct);ct.ThrowIfCancellationRequested();Set(RunState.Running,"繼續列印");
    }
    public async Task HeatAsync(double target,CancellationToken ct)
    {
        await session.SendAsync("M104 S"+Gcode.N(target),ct);
        if(target==0)return;
        var started=DateTime.UtcNow;DateTime? stable=null;
        while(true)
        {
            ct.ThrowIfCancellationRequested();
            await session.SendAsync("M105",ct);
            var t=session.Temperature;
            if(t is not null && Math.Abs(t.Temperature-target)<1) stable??=DateTime.UtcNow;else stable=null;
            if(stable.HasValue && DateTime.UtcNow-stable.Value>=TimeSpan.FromSeconds(3))return;
            if(DateTime.UtcNow-started>TimeSpan.FromMinutes(3))throw new IOException("3 分鐘內溫度未穩定，已中止列印。");
            Detail=$"等待噴頭 {Gcode.N(target)}°C，連續 ±1°C / 3 秒";Changed?.Invoke();
            await Task.Delay(400,ct);
        }
    }
    public async Task RunAsync(PrintJob job)
    {
        if(!job.CanPrint)throw new InvalidOperationException("預檢尚未通過。");if(Active)throw new InvalidOperationException("已有列印工作。");
        stop=new();var ct=stop.Token;Completed=0;Total=job.Commands.Count;pauseRequested=false;Set(RunState.Running,"準備列印");
        bool relativeE=false;double logicalE=0;
        try
        {
            foreach(var wire in new[]{"G90","M82","M220 S100","M221 S100","G92 E0"})await session.SendAsync(wire,ct);
            foreach(var c in job.Commands)
            {
                ct.ThrowIfCancellationRequested();await PausePoint(ct);Detail=$"第 {c.Line} 行 · {c.Wire}";Changed?.Invoke();
                if(c.Code=="M109")await HeatAsync(c.Get('S'),ct);
                else if(c.Code=="G4")await Task.Delay(TimeSpan.FromSeconds(c.Has('S')?c.Get('S'):c.Get('P')/1000),ct);
                else if(c.Code=="M0"){pauseRequested=true;await PausePoint(ct);}
                else
                {
                    if(c.Code=="G1" && c.Has('E'))
                    {
                        double delta=relativeE?c.Get('E'):c.Get('E')-logicalE;
                        if(delta!=0)
                        {
                            await session.SendAsync("M105",ct);
                            if(session.Temperature is not {Temperature:>=170})throw new IOException("噴頭實測低於 170°C，已阻止擠出／回抽。");
                        }
                    }
                    await session.SendAsync(c.Wire,ct);
                    if(c.Code=="M82")relativeE=false;if(c.Code=="M83")relativeE=true;
                    if(c.Code=="G92"&&c.Has('E'))logicalE=c.Get('E');
                    if(c.Code=="G1"&&c.Has('E'))logicalE=relativeE?logicalE+c.Get('E'):c.Get('E');
                }
                Completed++;Changed?.Invoke();
            }
            ct.ThrowIfCancellationRequested();await session.SendAsync("M104 S0");await session.SendAsync("M114");Set(RunState.Completed,"列印指令已完成，噴頭目標已關閉。");
        }
        catch(OperationCanceledException){await CoolAfterStop();Set(RunState.Stopped,session.Faulted?"停止傳送；連線故障，無法確認加熱關閉。":"已停止，已收到關閉加熱回覆。");}
        catch(Exception ex){await CoolAfterStop();Set(RunState.Failed,ex.Message+(session.Faulted?" 請現場確認加熱器；App 無法保證關閉。":" 已關閉加熱。"));}
        finally{stop.Dispose();stop=null;}
    }
    async Task CoolAfterStop(){if(!session.Faulted){try{await session.SendAsync("M104 S0");}catch{ /* Fault is exposed on session and state */ }}}
}
