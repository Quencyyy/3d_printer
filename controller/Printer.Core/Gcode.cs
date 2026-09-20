using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace Printer.Core;

public sealed record MachineProfile(double Width = 50, double Depth = 50, double Height = 50,
    double Nozzle = 0.4, double Filament = 1.75, double FirstLayer = 0.2, double PrintTemperature = 210)
{
    public void Validate()
    {
        double[] all = [Width, Depth, Height, Nozzle, Filament, FirstLayer, PrintTemperature];
        if (all.Any(v => !double.IsFinite(v)) || Width < 20 || Width > 1000 || Depth < 20 || Depth > 1000 || Height < 5 || Height > 1000)
            throw new ArgumentException("請填寫實際行程：X/Y 20–1000mm，Z 5–1000mm。");
        if (Nozzle < .2 || Nozzle > 1.2 || Filament < 1 || Filament > 3 || FirstLayer < .08 || FirstLayer > Nozzle * .8 || FirstLayer > 1)
            throw new ArgumentException("噴嘴、線徑或首層高度不合理（首層需小於噴嘴直徑的 80%）。");
        if (PrintTemperature < 170 || PrintTemperature > 240) throw new ArgumentException("此 PLA profile 的列印溫度範圍為 170–240°C。");
    }
}

public sealed record GCommand(string Code, IReadOnlyDictionary<char, double> Args, string Wire, int Line)
{
    public double Get(char p, double fallback = 0) => Args.TryGetValue(p, out var v) ? v : fallback;
    public bool Has(char p) => Args.ContainsKey(p);
}
public record Finding(int Line, string Message, bool Error = true);
public record Segment(double X1, double Y1, double X2, double Y2, double Z, bool Extruding, int CommandIndex);
public sealed class PrintJob
{
    public string Name { get; init; } = "";
    public List<GCommand> Commands { get; } = [];
    public List<Finding> Findings { get; } = [];
    public List<Segment> Segments { get; } = [];
    public bool CanPrint => Commands.Count > 0 && Findings.All(f => !f.Error);
}

public static class Gcode
{
    static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
    static readonly Regex Token = new(@"\G\s*([A-Z])\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))?", RegexOptions.Compiled);
    static readonly Dictionary<string, string> Allowed = new()
    {
        ["G0"]="XYZF", ["G1"]="XYZEF", ["G4"]="SP", ["G21"]="", ["G28"]="XYZ", ["G90"]="", ["G91"]="", ["G92"]="XYZE",
        ["M0"]="", ["M82"]="", ["M83"]="", ["M84"]="", ["M92"]="XYZE", ["M104"]="S", ["M105"]="", ["M109"]="S", ["M114"]="",
        ["M220"]="S", ["M221"]="S", ["M290"]="E", ["M301"]="PID", ["M400"]="", ["M500"]="", ["M503"]=""
    };
    public static string N(double n) => n.ToString("0.#####", Inv);
    public static GCommand? Parse(string line, int number = 0)
    {
        var b = new StringBuilder(); int depth = 0;
        foreach (char c in line)
        {
            if (c == ';' && depth == 0) break;
            if (c == '(') { depth++; continue; }
            if (c == ')') { if (--depth < 0) throw new FormatException("註解括號不成對。"); continue; }
            if (depth == 0) b.Append(char.ToUpperInvariant(c));
        }
        if (depth != 0) throw new FormatException("註解括號不成對。");
        var s = b.ToString().Trim(); if (s.Length == 0) return null;
        if (s.Any(c => c > 127) || s.Contains('*') || s.StartsWith('N')) throw new FormatException("請使用未加行號／checksum 的原始切片 G-code。");
        var first = Regex.Match(s, @"^([GM])(\d+)");
        if (!first.Success || !int.TryParse(first.Groups[2].Value, out var id)) throw new FormatException("無法辨識 G/M 指令。");
        string code = first.Groups[1].Value + id;
        if (!Allowed.TryGetValue(code, out var keys)) throw new FormatException($"FW 不支援 {code}，請先調整切片 profile。");
        int at = first.Length; var args = new Dictionary<char, double>();
        while (at < s.Length)
        {
            if (string.IsNullOrWhiteSpace(s[at..])) break;
            var m = Token.Match(s, at);
            if (!m.Success || m.Length == 0) throw new FormatException("參數格式錯誤。");
            char key = m.Groups[1].Value[0];
            if (!keys.Contains(key) || args.ContainsKey(key)) throw new FormatException($"{code} 有不支援或重複的 {key} 參數。");
            if (!m.Groups[2].Success && code != "G28") throw new FormatException($"{key} 缺少數值。");
            var v = m.Groups[2].Success ? double.Parse(m.Groups[2].Value, Inv) : 0;
            if (!double.IsFinite(v) || Math.Abs(v) > 1e6) throw new FormatException("參數超出有效數值範圍。");
            args.Add(key, v); at += m.Length;
        }
        if (code is "M104" or "M109" && (!args.ContainsKey('S') || args['S'] < 0 || args['S'] > 240)) throw new FormatException("需指定 S0–240°C。");
        if (code is "M220" or "M221" && (!args.ContainsKey('S') || args['S'] <= 0 || args['S'] > 200)) throw new FormatException("倍率需為 S1–200。");
        if (code == "M221" && args['S'] != 100) throw new FormatException("舊 FW 的 M221 有座標缺陷；目前只允許 S100，請在切片器調流量。");
        if (args.TryGetValue('F', out var f) && (f < 1 || f > 6000)) throw new FormatException("F 需為 1–6000 mm/min。");
        if (code == "G4" && (args.Count != 1 || args.Values.First() < 0 || (args.ContainsKey('S') ? args['S'] : args['P']/1000) > 600)) throw new FormatException("G4 需單一 S 或 P，最多 600 秒。");
        if (code is "M92" or "M301" && (args.Count == 0 || args.Values.Any(v => v < 0 || v > 10000) || (code == "M92" && args.Values.Any(v => v == 0)))) throw new FormatException("校正參數超出範圍。");
        if (code == "M290" && (!args.ContainsKey('E') || args['E'] <= 0)) throw new FormatException("進度值需為正 E。");
        string wire = code + string.Concat(args.Select(kv => " " + kv.Key + (code == "G28" ? "" : N(kv.Value))));
        // UNO typically has a 64-byte RX buffer. Leave room for LF and avoid truncation.
        if (Encoding.ASCII.GetByteCount(wire) > 60) throw new FormatException("標準化後超過 60 bytes，請縮短指令以免舊 FW 截斷。");
        return new GCommand(code, args, wire, number);
    }

    public static PrintJob Analyze(string text, string name, MachineProfile profile)
    {
        profile.Validate(); var job = new PrintJob { Name = name };
        bool abs = true, relativeE = false; var homed = new HashSet<char>();
        double x=0,y=0,z=0,e=0,target=0; bool warnedSmall=false;
        var lines = text.Replace("\r", "").Split('\n');
        if (lines.Length > 500000) { job.Findings.Add(new(0,"超過 500,000 行，請縮小列印檔。")); return job; }
        for (int i=0; i<lines.Length; i++)
        {
            GCommand? c;
            try { c=Parse(lines[i],i+1); } catch (Exception ex) when (ex is FormatException or OverflowException) { job.Findings.Add(new(i+1,ex.Message)); continue; }
            if(c is null) continue;
            if(c.Code is "G21" or "M290" or "M400")
            {
                job.Findings.Add(new(i+1,c.Code switch { "G21"=>"使用 mm；App 略過 FW 未實作的 G21。", "M290"=>"App 計算進度，略過 M290，避免繞過 FW 加熱逾時保護。", _=>"App 逐行等待完成，略過 FW 的 M400 音效。" },false)); continue;
            }
            if(c.Code is "M92" or "M301" or "M500" or "M503" or "M105" or "M114") { job.Findings.Add(new(i+1,$"列印檔不接受 {c.Code}；請使用控制面板。")); continue; }
            if(c.Code=="G92" && c.Args.Keys.Any(k=>k!='E')) { job.Findings.Add(new(i+1,"列印檔禁止改寫 XYZ 零點；請先完成機械校正。")); continue; }
            if(c.Code=="G90")abs=true;
            if(c.Code=="G91")abs=false;
            if(c.Code=="M82")relativeE=false;
            if(c.Code=="M83")relativeE=true;
            if(c.Code=="M84")homed.Clear();
            if(c.Code=="G28")
            {
                foreach(char a in c.Args.Count==0 ? "XYZ" : string.Concat(c.Args.Keys)) { homed.Add(a); if(a=='X')x=0; if(a=='Y')y=0; if(a=='Z')z=0; }
            }
            if(c.Code=="G92" && c.Has('E'))e=c.Get('E');
            if(c.Code is "M104" or "M109")target=c.Get('S');
            if(c.Code is "G0" or "G1")
            {
                double nx=c.Has('X')?(abs?c.Get('X'):x+c.Get('X')):x, ny=c.Has('Y')?(abs?c.Get('Y'):y+c.Get('Y')):y, nz=c.Has('Z')?(abs?c.Get('Z'):z+c.Get('Z')):z;
                double ne=c.Has('E')?(relativeE?e+c.Get('E'):c.Get('E')):e, de=ne-e;
                if(homed.Count<3)job.Findings.Add(new(i+1,"移動前需在檔案內 G28 歸零 XYZ（M84 後需重新歸零）。"));
                if(nx<0 || nx>profile.Width || ny<0 || ny>profile.Depth || nz<0 || nz>profile.Height)job.Findings.Add(new(i+1,$"超出設定行程：X{N(nx)} Y{N(ny)} Z{N(nz)}。"));
                if(de>25 || de< -10)job.Findings.Add(new(i+1,$"單段 E 改變 {N(de)}mm，請檢查 M82/M83，可能是長距離錯誤退料。"));
                if(Math.Abs(ne)>19000)job.Findings.Add(new(i+1,"E 接近 FW 的 20000mm 上限，請在切片器啟用定期 G92 E0。"));
                if(de!=0 && target<170)job.Findings.Add(new(i+1,"擠出／回抽前需設定至少 170°C，App 也會檢查實測溫度。"));
                if(de>0 && de<.04 && !warnedSmall) {job.Findings.Add(new(i+1,"小段擠出可能受舊 FW 四捨五入缺陷影響；仍需修 FW。",false)); warnedSmall=true;}
                if(nx!=x || ny!=y)job.Segments.Add(new(x,y,nx,ny,nz,de>0,job.Commands.Count));
                x=nx;y=ny;z=nz;e=ne;
            }
            job.Commands.Add(c);
        }
        if(job.Commands.Count==0)job.Findings.Add(new(0,"沒有可執行的指令。"));
        return job;
    }
    public static string FirstLayer(MachineProfile p)
    {
        p.Validate(); double left=5,front=5,right=Math.Min(p.Width-5,25),back=Math.Min(p.Depth-5,25),spacing=p.Nozzle*1.125;
        double area=Math.PI*p.Filament*p.Filament/4;
        var s=new StringBuilder("; Quency Printer / PLA first layer\n; Bed zero must already be mechanically calibrated. No bed/fan control.\nG21\nG90\nM82\nG28\n");
        s.AppendLine($"M109 S{N(p.PrintTemperature)}\nG1 Z3 F180\nG1 X{N(left)} Y{N(front)} F600\nG1 Z{N(p.FirstLayer)} F120\nG92 E0\nM83");
        double y=front; bool forward=true;
        while(y<=back)
        {
            double len=right-left;
            s.AppendLine($"G1 X{N(forward?right:left)} E{N(len*spacing*p.FirstLayer/area)} F600");
            if(y+spacing>back)break;
            y+=spacing;s.AppendLine($"G1 Y{N(y)} E{N(spacing*spacing*p.FirstLayer/area)} F600");forward=!forward;
        }
        s.AppendLine("G1 E-1 F180\nG91\nG1 Z3 F180\nG90\nM104 S0\nM82\n; Completed. Motors remain governed by firmware idle policy.");return s.ToString();
    }
}
