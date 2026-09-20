using System.IO.Ports;
using Printer.Core;
namespace Printer.Desktop;

public sealed class SerialTransport(string port) : IPrinterTransport
{
    readonly SerialPort serial=new(port,115200,Parity.None,8,StopBits.One){NewLine="\n",ReadTimeout=300,WriteTimeout=1500,DtrEnable=true,RtsEnable=false,Handshake=Handshake.None};
    readonly CancellationTokenSource closing=new();Task? reader;
    public string Name=>port;
    public event Action<string>? LineReceived;
    public event Action<Exception>? Failed;
    public async Task OpenAsync(CancellationToken ct)
    {
        await Task.Run(()=>serial.Open(),ct);
        await Task.Delay(2200,ct);
        serial.DiscardInBuffer();reader=Task.Run(()=>
        {
            var line=new System.Text.StringBuilder();
            while(!closing.IsCancellationRequested)
            {
                try
                {
                    int ch=serial.ReadChar();
                    if(ch=='\n'){LineReceived?.Invoke(line.ToString().TrimEnd('\r'));line.Clear();}
                    else if(ch>=0){if(line.Length>=2048)throw new IOException("串列回覆超過 2048 字元。");line.Append((char)ch);}
                }
                catch(TimeoutException){}
                catch(Exception ex){if(!closing.IsCancellationRequested)Failed?.Invoke(ex);break;}
            }
        });
    }
    public Task WriteAsync(string line,CancellationToken ct)=>Task.Run(()=>serial.Write(line+"\n"),ct);
    public async ValueTask DisposeAsync(){closing.Cancel();if(serial.IsOpen)serial.Close();if(reader is not null)await reader;serial.Dispose();closing.Dispose();}
}
public sealed class DemoTransport : IPrinterTransport
{
    public string Name=>"模擬印表機（不連接硬體）";
    public event Action<string>? LineReceived;
    public event Action<Exception>? Failed {add{} remove{}}
    double temp=25,target=0,x,y,z,e,eSteps=25;bool abs=true,relE;DateTime last=DateTime.UtcNow;bool closed;
    public Task OpenAsync(CancellationToken ct)=>Task.Delay(150,ct);
    void Reply(string s){if(!closed)LineReceived?.Invoke(s);}
    public async Task WriteAsync(string line,CancellationToken ct)
    {
        var c=Gcode.Parse(line)!;await Task.Delay(c.Code=="G28"?500:c.Code is "G0" or "G1"?65:20,ct);
        double elapsed=(DateTime.UtcNow-last).TotalSeconds;last=DateTime.UtcNow;
        double wanted=target>0?target:25;temp+=Math.Clamp(wanted-temp,-elapsed*12,elapsed*38);
        switch(c.Code)
        {
            case "M104":target=c.Get('S');Reply("ok Set temperature to "+Gcode.N(target));break;
            case "M105":Reply($"ok T:{Gcode.N(temp)} /{Gcode.N(target)} B:0.0 /0.0");break;
            case "M114":Reply($"ok X:{Gcode.N(x)} Y:{Gcode.N(y)} Z:{Gcode.N(z)} E:{Gcode.N(e)}");break;
            case "M503":foreach(var s in new[]{"ok Current settings","Kp = 0.6","Ki = 0.05","Kd = 1.2","Steps/mm X:25","Steps/mm Y:25","Steps/mm Z:25","Steps/mm E:"+Gcode.N(eSteps)})Reply(s);break;
            case "G90":abs=true;Reply("ok G90 XYZ absolute");break;
            case "G91":abs=false;Reply("ok G91 XYZ relative");break;
            case "M82":relE=false;Reply("ok M82 E absolute");break;
            case "M83":relE=true;Reply("ok M83 E relative");break;
            case "G28":foreach(char a in c.Args.Count==0?"XYZ":string.Concat(c.Args.Keys)){if(a=='X')x=0;if(a=='Y')y=0;if(a=='Z')z=0;Reply($"ok {a} Homed");}Reply("ok G28 Done");break;
            case "G92":if(c.Has('E'))e=c.Get('E');Reply("ok G92 E origin reset");break;
            case "G0":case "G1":if(c.Has('X'))x=abs?c.Get('X'):x+c.Get('X');if(c.Has('Y'))y=abs?c.Get('Y'):y+c.Get('Y');if(c.Has('Z'))z=abs?c.Get('Z'):z+c.Get('Z');if(c.Has('E'))e=relE?e+c.Get('E'):c.Get('E');Reply("ok Move");break;
            case "M92":if(c.Has('E'))eSteps=c.Get('E');Reply("ok Steps per mm updated");break;
            case "M500":Reply("ok Settings saved");break;
            case "M84":Reply("ok Motors disabled");break;
            case "M220":Reply("ok Feedrate scale "+Gcode.N(c.Get('S'))+"%");break;
            case "M221":Reply("ok Flow scale "+Gcode.N(c.Get('S'))+"%");break;
            case "M301":Reply("ok Kp:0.6 Ki:0.05 Kd:1.2");break;
            default:Reply("error: unsupported demo command");break;
        }
    }
    public ValueTask DisposeAsync(){closed=true;return ValueTask.CompletedTask;}
}
