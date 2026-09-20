using Printer.Core;

int count=0;
void Check(bool value,string name){if(!value)throw new Exception("FAIL: "+name);Console.WriteLine("PASS "+name);count++;}
void Reject(string line){try{Gcode.Parse(line);throw new Exception("Accepted invalid command: "+line);}catch(FormatException){count++;Console.WriteLine("PASS reject "+line);}}

Check(Gcode.Parse("G1X1 ; E10")!.Wire=="G1 X1","strip inline comment before parsing");
Check(Gcode.Parse("g1 x1 (E10) y2")!.Wire=="G1 X1 Y2","parenthesis and case normalization");
Check(Gcode.Parse(" ; 註解") is null,"Chinese comment ignored");
Check(Gcode.Parse("G1X1E2")!.Wire=="G1 X1 E2","separate E from exponent-like compact syntax");
foreach(var cmd in new[]{"G1 XNaN","G1 X1 X2","M104","M104 S241","M104 S-1","M221 S50","M190 S60","M106 S255","G0 E1","M92 E0","G4 S2 P3","G1 X1.2.3","G1 X1 (oops","N1 G1 X2*12","G1 X1e99999999"})Reject(cmd);
var profile=new MachineProfile();var job=Gcode.Analyze(Gcode.FirstLayer(profile),"first-layer",profile);
Check(job.CanPrint,"generated first layer passes preflight");
Check(job.Segments.Count>20,"generated path preview populated");
Check(job.Commands.All(c=>c.Code is not "G21" and not "M290"),"firmware-incompatible metadata removed");
Check(!Gcode.Analyze("G28\nG1 X51", "bounds",profile).CanPrint,"out of bounds blocked");
Check(!Gcode.Analyze("G1 X1", "home",profile).CanPrint,"unhomed print blocked");
Check(!Gcode.Analyze("G28\nG1 E1", "cold",profile).CanPrint,"unheated extrusion blocked");
Check(!Gcode.Analyze("G28\nM109 S200\nG92 E100\nG91\nG1 E-2", "retract",profile).CanPrint,"README excessive retract caught");
Check(!Gcode.Analyze("G28\nG92 Z0", "offset",profile).CanPrint,"unverified XYZ origin override blocked");
Check(!Gcode.Analyze("G28\nM84\nG1 X1", "release",profile).CanPrint,"rehoming required after disable");
Check(Gcode.Analyze("G28\nG1 X1\nM290 E100", "progress",profile).Commands.All(c=>c.Code!="M290"),"M290 never sent");
Check(!LegacySession.Matcher("G28")("ok X Homed"),"intermediate G28 ack ignored");
Check(LegacySession.Matcher("G28")("ok G28 Done"),"final G28 ack accepted");
Check(!LegacySession.Matcher("M503")("ok Current settings"),"M503 header not mistaken for complete");
Check(!LegacySession.Matcher("G1")("ok T:200 /200"),"temperature ack cannot complete movement");

var transport=new ScriptTransport();await using var session=new LegacySession(transport);
await session.ConnectAsync(CancellationToken.None);
Check(session.Ready && session.Temperature?.Temperature==200,"connection handshake and telemetry");
Check(transport.Sent[0]=="M104 S0","connection begins by turning off heater");
transport.HoldMove=true;var move=session.SendAsync("G1 X1");await Task.Delay(30);
transport.Emit("ok T:210 /210");Check(!move.IsCompleted,"unsolicited temperature does not release pending move");
var next=session.SendAsync("M114");await Task.Delay(30);Check(transport.Sent[^1]=="G1 X1","single in-flight command");
transport.Emit("ok Move X1");await move;await next;Check(transport.Sent[^1]=="M114","next command follows completed move");
transport.HoldMove=false;

var runner=new JobRunner(session);var tiny=Gcode.Analyze("G28\nG4 S0.15\nM0\nG1 X1\nM104 S0","host commands",profile);
var run=runner.RunAsync(tiny);
await Until(()=>runner.State==RunState.Paused);
Check(!transport.Sent.Any(s=>s.StartsWith("G4")||s=="M0"),"dwell and pause handled in host");
int pausedCount=transport.Sent.Count;await Task.Delay(60);Check(transport.Sent.Count==pausedCount,"host pause sends no queued commands");runner.Resume();await run;
Check(runner.State==RunState.Completed,"pause then resume completes print");
Check(transport.Sent[^2]=="M104 S0","job completion turns heater off");

var waiting=Gcode.Analyze("G28\nM109 S210\nG1 X1","heat",profile);
transport.HoldTemperature=25;var heatRunner=new JobRunner(session);var heating=heatRunner.RunAsync(waiting);
await Until(()=>transport.Sent.Contains("M104 S210"));heatRunner.Stop();await heating;
Check(heatRunner.State==RunState.Stopped,"stop while waiting for heat is responsive");
Check(!transport.Sent.Any(s=>s.StartsWith("M109")),"M109 never transmitted to faulty legacy firmware");
Check(transport.Sent[^1]=="M104 S0","stop after heating sends heater off");

transport.HoldTemperature=200;transport.HoldMove=true;int before=transport.Sent.Count;
var stopRunner=new JobRunner(session);var moving=stopRunner.RunAsync(Gcode.Analyze("G28\nG1 X2\nG1 X3","stop",profile));
await Until(()=>transport.Sent.Skip(before).Contains("G1 X2"));stopRunner.Stop();await Task.Delay(50);
Check(transport.Sent[^1]=="G1 X2","stop never sends bytes before move acknowledgement");transport.Emit("ok Move X2");await moving;
Check(!transport.Sent.Skip(before).Contains("G1 X3"),"stop does not execute next move");
Check(transport.Sent[^1]=="M104 S0","stop cools after current move completes");

var badTransport=new ScriptTransport();await using var bad=new LegacySession(badTransport);await bad.ConnectAsync(default);badTransport.HoldMove=true;
try{await bad.SendAsync("G1 X1",timeout:TimeSpan.FromMilliseconds(40));throw new Exception("Timeout not detected");}catch(IOException){}
Check(bad.Faulted,"timeout latches protocol fault");int sent=badTransport.Sent.Count;
try{await bad.SendAsync("G1 X2");}catch(IOException){}
Check(badTransport.Sent.Count==sent,"no automatic retry or new command after desync");

var sensorTransport=new ScriptTransport();await using var sensor=new LegacySession(sensorTransport);await sensor.ConnectAsync(default);
sensorTransport.Emit("ok T:450 /200 B:0 /0");Check(sensor.Faulted,"out-of-range sensor reply latches fault");
var errorTransport=new ScriptTransport();await using var error=new LegacySession(errorTransport);await error.ConnectAsync(default);errorTransport.HoldMove=true;
var interrupted=error.SendAsync("G1 X1");errorTransport.Emit("ERROR: Temp sensor fault");
try{await interrupted;throw new Exception("Firmware error not propagated");}catch(IOException){}
Check(error.Faulted,"firmware thermal error interrupts pending command");
Console.WriteLine($"ALL {count} CHECKS PASSED");
if(args.Length>0){Directory.CreateDirectory(args[0]);File.WriteAllText(Path.Combine(args[0],"first-layer-demo.gcode"),Gcode.FirstLayer(profile));}
static async Task Until(Func<bool> condition){for(int i=0;i<200;i++){if(condition())return;await Task.Delay(10);}throw new Exception("Timed out waiting for test state");}
sealed class ScriptTransport:IPrinterTransport
{
 public event Action<string>? LineReceived;public event Action<Exception>? Failed{add{}remove{}}
 public string Name=>"Scripted";public List<string> Sent {get;}=[];public bool HoldMove;public double HoldTemperature=200;
 public Task OpenAsync(CancellationToken ct)=>Task.CompletedTask;
 public void Emit(string line)=>LineReceived?.Invoke(line);
 public Task WriteAsync(string line,CancellationToken ct)
 {
  Sent.Add(line);var c=Gcode.Parse(line)!;
  switch(c.Code)
  {
   case "G1":if(!HoldMove)Emit("ok Move");break;
   case "G28":Emit("ok X Homed");Emit("ok Y Homed");Emit("ok Z Homed");Emit("ok G28 Done");break;
   case "M105":Emit($"ok T:{HoldTemperature} /200 B:0 /0");break;
   case "M104":Emit("ok Set temperature to "+c.Get('S'));break;
   case "M114":Emit("ok X:0 Y:0 Z:0 E:0");break;
   case "M503":Emit("ok Current settings");Emit("Steps/mm E:25");break;
   case "G90":Emit("ok G90 XYZ absolute");break;
   case "M82":Emit("ok M82 E absolute");break;
   case "M220":Emit("ok Feedrate scale 100%");break;
   case "M221":Emit("ok Flow scale 100%");break;
   case "G92":Emit("ok G92 E origin reset");break;
   default:throw new Exception("Unexpected test command "+line);
  }
  return Task.CompletedTask;
 }
 public ValueTask DisposeAsync()=>ValueTask.CompletedTask;
}
