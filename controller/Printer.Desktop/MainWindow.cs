using System.Globalization;
using System.IO.Ports;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using Printer.Core;

namespace Printer.Desktop;
public sealed class MainWindow:Window
{
    static readonly IBrush Ink=B("#E7EDF5"),Muted=B("#92A6BD"),Accent=B("#F4B56A"),Green=B("#43D9B0");
    static IBrush B(string s)=>new SolidColorBrush(Color.Parse(s));
    readonly string dataFolder=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"QuencyPrinter");
    MachineProfile profile=new();LegacySession? session;JobRunner? runner;PrintJob? job;string jobText="";
    readonly List<string> logs=[];readonly object logLock=new();readonly List<Control> manual=[];
    readonly ComboBox portBox=new(){MinWidth=180,HorizontalAlignment=HorizontalAlignment.Stretch};
    readonly TextBlock connection=Text("未連線",13),temperature=Text("—",44),target=Text("目標 — °C",13),coords=Text("X —     Y —     Z —",15);
    readonly TextBlock message=Text("選擇模擬或 USB 串列連線，先試用再接機器。",13),jobName=Text("還沒有載入列印檔",20,Ink),jobInfo=Text("載入 .gcode，或建立首層測試檔。",13),progressText=Text("等待工作",13);
    readonly TextBox tempBox=Input("210"),distance=Input("1"),extrudeLength=Input("10"),oldSteps=Input("25"),asked=Input("10"),actual=Input("10");
    readonly TextBox width=Input("50"),depth=Input("50"),height=Input("50"),nozzle=Input("0.4"),filament=Input("1.75"),layer=Input("0.2");
    readonly TextBox findings=new(){IsReadOnly=true,AcceptsReturn=true,TextWrapping=TextWrapping.Wrap,MinHeight=90,MaxHeight=160};
    readonly TextBox logBox=new(){IsReadOnly=true,AcceptsReturn=true,TextWrapping=TextWrapping.NoWrap,MinHeight=410,FontFamily=new FontFamily("Cascadia Mono,Menlo,Consolas"),FontSize=12};
    readonly TemperatureChart chart=new(){Height=95};readonly BedPreview bed=new(){Height=245};
    readonly ProgressBar progress=new(){Minimum=0,Maximum=100,Height=7};
    readonly Button connectButton=new(){Content="連線",HorizontalAlignment=HorizontalAlignment.Stretch,HorizontalContentAlignment=HorizontalAlignment.Center},startButton=new(){Content="開始列印"},pauseButton=new(){Content="暫停"},stopButton=new(){Content="停止並關熱"};
    readonly DispatcherTimer timer=new(){Interval=TimeSpan.FromSeconds(1)};
    bool busy,polling,homed,closingAllowed,connecting;DateTime lastSample;string? lastLogText;
    public MainWindow(string[] args)
    {
        Title="Quency Printer · 專用控制台";Width=1220;Height=940;MinWidth=1040;MinHeight=780;
        Background=B("#0B1420");Foreground=Ink;FontFamily=new FontFamily("Microsoft JhengHei,PingFang TC,Noto Sans CJK TC");FontSize=14;
        LoadProfile();
        var root=new Grid{RowDefinitions=new("Auto,*,Auto,Auto"),Margin=new Thickness(28,22)};
        var header=new Grid{ColumnDefinitions=new("*,Auto"),Margin=new Thickness(0,0,0,22)};
        var brand=new StackPanel{Spacing=4};brand.Children.Add(Text("QUENCY / PRINTER",25,Ink,true));brand.Children.Add(Text("為你的 DIY 韌體而做。把第一層印穩，再往上。",13));header.Children.Add(brand);
        var badge=new StackPanel{Spacing=5,HorizontalAlignment=HorizontalAlignment.Right};badge.Children.Add(Text("FW 專用 · v0.1.0",12,Accent));badge.Children.Add(connection);Grid.SetColumn(badge,1);header.Children.Add(badge);root.Children.Add(header);
        var columns=new Grid{ColumnDefinitions=new("320,22,*")};Grid.SetRow(columns,1);
        var left=new StackPanel{Spacing=14};left.Children.Add(ConnectionCard());left.Children.Add(TemperatureCard());left.Children.Add(MotionCard());
        var leftScroll=new ScrollViewer{Content=left,VerticalScrollBarVisibility=Avalonia.Controls.Primitives.ScrollBarVisibility.Auto};columns.Children.Add(leftScroll);
        var tabs=new TabControl{ItemsSource=new[]{new TabItem{Header="列印工作",Content=PrintPanel()},new TabItem{Header="機器與校正",Content=CalibrationPanel()},new TabItem{Header="指令紀錄",Content=LogPanel()}}};Grid.SetColumn(tabs,2);columns.Children.Add(tabs);root.Children.Add(columns);
        var footer=new Border{Background=B("#152338"),CornerRadius=new CornerRadius(8),Padding=new Thickness(14,10),Margin=new Thickness(0,16,0,0),Child=message};Grid.SetRow(footer,3);root.Children.Add(footer);
        var execution=Card("列印控制",Stack(progress,progressText,Row(startButton,pauseButton,stopButton),Text("停止需等當前指令完成，再關閉加熱；機械危險請用實體斷電。",11)));
        execution.Margin=new Thickness(0,14,0,0);Grid.SetRow(execution,2);root.Children.Add(execution);Content=root;
        connectButton.Click+=async(_,_)=>await Ui(ConnectToggle);
        startButton.Click+=async(_,_)=>await Start();pauseButton.Click+=(_,_)=>{if(runner?.State==RunState.Paused)runner.Resume();else runner?.Pause();Update();};
        stopButton.Click+=(_,_)=>{runner?.Stop();Update();};
        timer.Tick+=async(_,_)=>await Tick();timer.Start();Closing+=OnClosing;
        Opened+=async(_,_)=>
        {
            if(args.Contains("--demo"))
            {
                await Ui(ConnectToggle);LoadText(Gcode.FirstLayer(profile),"PLA 首層測試 · 20 × 20mm");
                if(args.Contains("--screenshot"))
                {
                    await Task.Delay(1500);
                    var bitmap=new Avalonia.Media.Imaging.RenderTargetBitmap(new PixelSize((int)Bounds.Width,(int)Bounds.Height),new Vector(96,96));
                    bitmap.Render(this);bitmap.Save(Path.Combine(AppContext.BaseDirectory,"preview.png"));bitmap.Dispose();
                }
            }
        };
        RefreshPorts();Update();
    }
    static TextBlock Text(string t,double size=14,IBrush? color=null,bool bold=false)=>new(){Text=t,FontSize=size,Foreground=color??Muted,FontWeight=bold?FontWeight.SemiBold:FontWeight.Normal,TextWrapping=TextWrapping.Wrap};
    static TextBox Input(string s)=>new(){Text=s,MinWidth=60,HorizontalAlignment=HorizontalAlignment.Stretch};
    static StackPanel Stack(params Control[] children){var p=new StackPanel{Spacing=10};foreach(var c in children)p.Children.Add(c);return p;}
    static Control Row(params Control[] controls){var g=new Grid{ColumnDefinitions=new(string.Join(",",controls.Select(_=>"*"))),ColumnSpacing=8};for(int i=0;i<controls.Length;i++){Grid.SetColumn(controls[i],i);g.Children.Add(controls[i]);}return g;}
    static Border Card(string title,Control content)=>new(){Background=B("#142132"),CornerRadius=new CornerRadius(12),Padding=new Thickness(18),Child=Stack(Text(title,12,Muted,true),content)};
    Button Action(string label,Func<Task> fn,bool needsConnection=false,bool accent=false)
    {
        var b=new Button{Content=label,HorizontalAlignment=HorizontalAlignment.Stretch,HorizontalContentAlignment=HorizontalAlignment.Center,MinHeight=34};
        if(accent){b.Background=Accent;b.Foreground=B("#15202E");}
        b.Click+=async(_,_)=>await Ui(fn);if(needsConnection)manual.Add(b);return b;
    }
    Control ConnectionCard()=>Card("01 / 連接你的印表機",Stack(portBox,Row(connectButton,Action("重新掃描",()=>{RefreshPorts();return Task.CompletedTask;})),Text("USB 串列 · 115200 baud\n模擬模式不會操作任何硬體。",12)));
    Control TemperatureCard()=>Card("02 / 噴頭溫度",Stack(temperature,target,chart,Text("實測 ━ 綠色    目標 ━ 灰色   ·   最近 3 分鐘",11),Row(tempBox,Action("設定 °C",async()=>{double t=Value(tempBox,0,240);await Require().SendAsync("M104 S"+Gcode.N(t));},true)),Action("關閉加熱",async()=>await Require().SendAsync("M104 S0"),true),Text("只有噴頭控制；此 FW 沒有熱床與風扇控制。",11)));
    Control MotionCard()
    {
        var jog=new Grid{ColumnDefinitions=new("*,*,*"),RowDefinitions=new("Auto,Auto,Auto"),RowSpacing=6,ColumnSpacing=6};
        void Add(string label,int row,int col,char axis,int sign){var b=Action(label,()=>Jog(axis,sign),true);Grid.SetRow(b,row);Grid.SetColumn(b,col);jog.Children.Add(b);}
        Add("Y +",0,1,'Y',1);Add("X −",1,0,'X',-1);Add("X +",1,2,'X',1);Add("Y −",2,1,'Y',-1);Add("Z +",0,2,'Z',1);Add("Z −",2,2,'Z',-1);
        return Card("03 / 手動控制",Stack(coords,Text("韌體回報座標，不是實際位置感測。",11),Row(Text("每次移動 mm",12),distance),jog,Action("XYZ 歸零",async()=>{await Require().SendAsync("G28");homed=true;await Require().SendAsync("M114");},true),Row(Text("進／退料 mm",12),extrudeLength),Row(Action("進料 +",()=>Extrude(1),true),Action("退料 −",()=>Extrude(-1),true)),Text("擠出需 ≥170°C。舊 FW 的 Z 預設每步 0.04mm，且停止 3 秒會釋放馬達。",11)));
    }
    Control PrintPanel()
    {
        startButton.Background=Accent;startButton.Foreground=B("#15202E");startButton.HorizontalAlignment=HorizontalAlignment.Stretch;
        pauseButton.HorizontalAlignment=stopButton.HorizontalAlignment=HorizontalAlignment.Stretch;
        stopButton.Background=B("#51333C");
        var content=Stack(
            new Border{Background=B("#302B24"),CornerRadius=new CornerRadius(8),Padding=new Thickness(12),Child=Text("舊 FW 相容模式：App 處理加熱等待與指令回覆；步數、Z 保持力與熱保護缺陷仍需修韌體。",12,Accent)},
            Card("列印檔",Stack(jobName,jobInfo,Row(Action("載入 G-code",OpenFile),Action("建立首層測試",()=>{LoadText(Gcode.FirstLayer(profile),"PLA 首層測試.gcode");return Task.CompletedTask;})),Action("另存目前 G-code",SaveGcode))),
            Card("路徑預覽 · XY 俯視",Stack(bed,Text("左下為 X0 / Y0  ·  橘色：擠出  ·  灰色：空走  ·  綠色：已完成\n所有層疊加顯示；大型檔案僅簡化繪圖，不略過指令檢查。",11))),
            Card("預檢結果",findings)
        );return new ScrollViewer{Content=content,Margin=new Thickness(0,14,0,0)};
    }
    Control CalibrationPanel()
    {
        return new ScrollViewer{Margin=new Thickness(0,14,0,0),Content=Stack(
            Card("機器設定",Stack(Text("行程預設 50mm 來自舊 README 範例，請改成實機數值。床面 Z=0 需先機械校正；App 不會假裝替舊 FW 做自動調平。",13),Row(Field("X 行程 mm",width),Field("Y 行程 mm",depth),Field("Z 行程 mm",height)),Row(Field("噴嘴 mm",nozzle),Field("耗材直徑 mm",filament),Field("首層高度 mm",layer)),Action("儲存機器設定",SaveProfile))),
            Card("E 軸校正",Stack(Text("先在穩定溫度下低速進料並量測。若齒輪打滑或堵頭，先排除原因，不用加大步數補償。",13),Row(Field("目前 steps/mm",oldSteps),Field("命令進料 mm",asked),Field("實測進料 mm",actual)),Action("計算新 steps/mm",()=>{double n=NewSteps();SetMessage($"建議 E steps/mm = {Gcode.N(n)}；確認量測後可套用。",false);return Task.CompletedTask;}),Action("套用 E 校正並儲存",ApplyCalibration,true),Text("套用時先關熱，再 M92 E… / M500，避免舊 FW 儲存加熱目標。",11))),
            Card("首層操作順序",Stack(Text("1   校正 E 實際進料量。\n2   固定床面、限位與噴頭，調平四角／中央。\n3   建立可重現的床面零點。\n4   產生首層測試，確認溫度與有效行程。\n5   每次只改一項，連續三次成功再增加速度。",14,Ink),Text("首層測試使用當前噴嘴、線徑、層高與設定溫度，速度 10mm/s。不含熱床或風扇命令。",12))),
            Card("目前 FW",Stack(Text("Quencyyy/3d_printer\na2c6d92 · 2026-02-24\n相容設定：XYZ 與 E 座標模式分開。",13),Action("讀取 FW 設定 M503",async()=>{await Require().SendAsync("M503");ReadStepsFromLog();},true),Text("進度由 App 計算，不傳 M290。M109、G4、M0 由 App 管理。M221 僅允許 100%；加熱上限 240°C（PLA 用途）。",12)))
        )};
    }
    static Control Field(string label,Control input)=>Stack(Text(label,12),input);
    Control LogPanel()=>Stack(new Border{Margin=new Thickness(0,14,0,0),Child=Text("逐行保留 TX / RX，方便一起追查韌體。最近 5,000 筆可匯出。",13)},logBox,Row(Action("匯出紀錄",ExportLog),Action("讀取溫度",async()=>await Require().SendAsync("M105"),true),Action("讀取座標",async()=>await Require().SendAsync("M114"),true)));
    void RefreshPorts()
    {
        string? selected=portBox.SelectedItem as string;var ports=new List<string>{"模擬印表機（不接硬體）"};
        try{ports.AddRange(SerialPort.GetPortNames().Order());}catch(Exception ex){AddLog("! 無法列舉串列埠："+ex.Message);}
        portBox.ItemsSource=ports;portBox.SelectedItem=selected is not null&&ports.Contains(selected)?selected:ports[0];
    }
    async Task ConnectToggle()
    {
        if(session is not null)
        {
            if(!session.Faulted)await session.SendAsync("M104 S0");await session.DisposeAsync();session=null;runner=null;homed=false;temperature.Text="—";target.Text="目標 — °C";coords.Text="X —     Y —     Z —";chart.Points.Clear();chart.InvalidateVisual();SetMessage("已斷線。",false);return;
        }
        connecting=true;chart.Points.Clear();lastSample=default;homed=false;
        try
        {
            IPrinterTransport t=portBox.SelectedIndex==0?new DemoTransport():new SerialTransport((string)(portBox.SelectedItem??throw new InvalidOperationException("請選擇串列埠。")));
            session=new(t);session.Log+=AddLog;session.Changed+=()=>Dispatcher.UIThread.Post(Update);
            await session.ConnectAsync(CancellationToken.None);runner=new(session);runner.Changed+=()=>Dispatcher.UIThread.Post(Update);ReadStepsFromLog();
            SetMessage(t is DemoTransport?"模擬模式已連線，所有操作都不會驅動機器。":"已連線並送出關熱。USB 連線可能重置 Arduino；請確認實際機器狀態。",false);
        }
        catch{if(session is not null)await session.DisposeAsync();session=null;throw;}
        finally{connecting=false;}
    }
    LegacySession Require()=>session is {Ready:true,Faulted:false}?session:throw new InvalidOperationException("請先連線。故障連線需檢查機器後重連。");
    async Task Jog(char axis,int sign)
    {
        var s=Require();if(!homed)throw new InvalidOperationException("手動 XYZ 移動前請先歸零，並確認機構方向與行程。");
        double amount=Value(distance,.04,10)*sign;if(axis=='Z')amount=Math.Round(amount/.04)*.04;
        await s.SendAsync("M114");var p=s.Position??throw new IOException("沒有座標回覆。");double here=axis=='X'?p.X:axis=='Y'?p.Y:p.Z,limit=axis=='X'?profile.Width:axis=='Y'?profile.Depth:profile.Height;
        if(here+amount<0 || here+amount>limit)throw new InvalidOperationException("移動會超出設定行程。");
        await s.SendAsync("G91");await s.SendAsync($"G1 {axis}{Gcode.N(amount)} F{(axis=='Z'?120:600)}");await s.SendAsync("G90");await s.SendAsync("M114");
    }
    async Task Extrude(int sign)
    {
        var s=Require();double amount=Value(extrudeLength,.04,25)*sign;await s.SendAsync("M105");
        if(s.Temperature is not {Temperature:>=170})throw new InvalidOperationException("噴頭低於 170°C，先預熱再進／退料。");
        await s.SendAsync("M83");await s.SendAsync($"G1 E{Gcode.N(amount)} F60");await s.SendAsync("M82");await s.SendAsync("M114");
    }
    static double Value(TextBox box,double min,double max)
    {
        if(!double.TryParse(box.Text,NumberStyles.Float,CultureInfo.InvariantCulture,out var n)||!double.IsFinite(n)||n<min||n>max)throw new ArgumentException($"請輸入 {min}–{max} 的有效數字（小數點用 .）。");return n;
    }
    async Task Ui(Func<Task> action)
    {
        if(busy||runner?.Active==true){SetMessage("請先暫停／停止目前工作並等它完成。",true);return;}
        busy=true;Update();try{await action();}catch(Exception ex){SetMessage(ex.Message,true);AddLog("! "+ex.Message);}finally{busy=false;Update();}
    }
    void SetMessage(string s,bool error){message.Text=s;message.Foreground=error?B("#FFABA7"):Ink;}
    void AddLog(string s){lock(logLock){logs.Add(DateTime.Now.ToString("HH:mm:ss.fff")+" "+s);if(logs.Count>5000)logs.RemoveRange(0,logs.Count-5000);}}
    async Task Tick()
    {
        Update();string text;lock(logLock)text=string.Join(Environment.NewLine,logs.TakeLast(450));if(lastLogText!=text){lastLogText=text;logBox.Text=text;logBox.CaretIndex=text.Length;}
        if(polling||busy||connecting||session is not {Ready:true,Faulted:false}||runner?.Active==true&&runner.State!=RunState.Paused)return;
        polling=true;try{await session.SendAsync("M105");}catch(Exception ex){SetMessage(ex.Message,true);}finally{polling=false;}
    }
    void Update()
    {
        bool active=runner?.Active==true,connected=session is {Ready:true,Faulted:false};
        connectButton.Content=session is null?"連線":"斷線";connectButton.IsEnabled=!busy&&!active;portBox.IsEnabled=session is null&&!busy;
        connection.Text=session is null?"● 未連線":session.Faulted?"● 連線故障":connecting?"● 連線中…":"● "+session.Name;
        connection.Foreground=session?.Faulted==true?B("#FFABA7"):connected?Green:Muted;
        foreach(var c in manual)c.IsEnabled=connected&&!busy&&!active;
        startButton.IsEnabled=connected&&!busy&&!active&&job?.CanPrint==true;pauseButton.IsEnabled=active&&runner!.State is RunState.Running or RunState.Paused;stopButton.IsEnabled=active&&runner!.State!=RunState.Stopping;
        pauseButton.Content=runner?.State==RunState.Paused?"繼續":"暫停";
        if(session?.Temperature is {} t)
        {
            temperature.Text=t.Temperature.ToString("0.0",CultureInfo.InvariantCulture)+" °C";temperature.Foreground=Green;target.Text=$"目標 {t.Target:0} °C   ·   更新 {(DateTime.UtcNow-t.At).TotalSeconds:0}s 前";
            if(t.At!=lastSample){chart.Points.Add(t);if(chart.Points.Count>600)chart.Points.RemoveAt(0);lastSample=t.At;chart.InvalidateVisual();}
        }
        if(session?.Position is {} p)coords.Text=$"X {p.X:0.00}   Y {p.Y:0.00}   Z {p.Z:0.00}\nE {p.E:0.00}";
        if(runner is not null){progress.Value=runner.Total>0?100.0*runner.Completed/runner.Total:0;progressText.Text=$"{runner.Completed} / {runner.Total} 指令 · {runner.Detail}";bed.Completed=runner.Completed;bed.InvalidateVisual();}
        if(session?.Faulted==true)SetMessage(session.FaultReason,true);
    }
    async Task Start()
    {
        if(busy||runner?.Active==true||job is null)return;
        try{Require();if(runner is null)return;LoadText(jobText,job.Name);if(!job!.CanPrint)throw new InvalidOperationException("請先修正預檢錯誤。");homed=false;await runner.RunAsync(job);SetMessage(runner.Detail,runner.State==RunState.Failed);}
        catch(Exception ex){SetMessage(ex.Message,true);}Update();
    }
    void LoadText(string text,string name)
    {
        if(runner?.Active==true)throw new InvalidOperationException("執行期間不能替換列印檔。");
        jobText=text;job=Gcode.Analyze(text,name,profile);jobName.Text=name;int errors=job.Findings.Count(f=>f.Error),notes=job.Findings.Count-errors;
        jobInfo.Text=$"{job.Commands.Count:N0} 個指令   ·   {job.Segments.Count:N0} 段路徑   ·   {profile.Width} × {profile.Depth}mm 平台";
        findings.Text=errors==0?$"✓ 預檢通過 · {notes} 項相容處理／提醒\n":"✕ "+errors+" 項錯誤，尚不能列印\n";
        findings.Text+=string.Join("\n",job.Findings.OrderByDescending(f=>f.Error).Take(80).Select(f=>$"{(f.Error?"錯誤":"提醒")} · 行 {f.Line}：{f.Message}"));
        if(job.Findings.Count>80)findings.Text+="\n…其餘項目請依序修正後重新載入。";
        bed.Job=job;bed.Profile=profile;bed.Completed=0;bed.InvalidateVisual();Update();
    }
    async Task OpenFile()
    {
        var files=await StorageProvider.OpenFilePickerAsync(new(){Title="載入切片 G-code",AllowMultiple=false,FileTypeFilter=[new("G-code"){Patterns=["*.gcode","*.gco","*.gc","*.txt"]}]});
        if(files.Count==0)return;await using var stream=await files[0].OpenReadAsync();if(stream.CanSeek&&stream.Length>32*1024*1024)throw new IOException("檔案超過 32MB，請縮小列印檔。");
        using var reader=new StreamReader(stream);var text=await reader.ReadToEndAsync();LoadText(text,files[0].Name);
    }
    async Task SaveGcode(){if(job is null)throw new InvalidOperationException("請先載入或建立測試檔。");await SaveText("另存 G-code",job.Name.EndsWith(".gcode")?job.Name:"first-layer.gcode",jobText);}
    async Task ExportLog(){string text;lock(logLock)text=string.Join(Environment.NewLine,logs);await SaveText("匯出指令紀錄","quency-printer-log.txt",text);}
    async Task SaveText(string title,string name,string text){var file=await StorageProvider.SaveFilePickerAsync(new(){Title=title,SuggestedFileName=name});if(file is null)return;await using var stream=await file.OpenWriteAsync();stream.SetLength(0);await using var writer=new StreamWriter(stream);await writer.WriteAsync(text);SetMessage("已儲存 "+file.Name,false);}
    void LoadProfile()
    {
        try{var path=Path.Combine(dataFolder,"profile.json");if(File.Exists(path)){var p=JsonSerializer.Deserialize<MachineProfile>(File.ReadAllText(path));p?.Validate();if(p is not null)profile=p;}}catch(Exception ex){AddLog("! 設定檔無效，使用預設："+ex.Message);}
        width.Text=Gcode.N(profile.Width);depth.Text=Gcode.N(profile.Depth);height.Text=Gcode.N(profile.Height);nozzle.Text=Gcode.N(profile.Nozzle);filament.Text=Gcode.N(profile.Filament);layer.Text=Gcode.N(profile.FirstLayer);tempBox.Text=Gcode.N(profile.PrintTemperature);
    }
    Task SaveProfile()
    {
        var p=new MachineProfile(Value(width,20,1000),Value(depth,20,1000),Value(height,5,1000),Value(nozzle,.2,1.2),Value(filament,1,3),Value(layer,.08,1),Value(tempBox,170,240));p.Validate();
        Directory.CreateDirectory(dataFolder);File.WriteAllText(Path.Combine(dataFolder,"profile.json"),JsonSerializer.Serialize(p,new JsonSerializerOptions{WriteIndented=true}));profile=p;
        if(job is not null)LoadText(jobText,job.Name);SetMessage("已儲存設定並重新預檢目前檔案。",false);return Task.CompletedTask;
    }
    double NewSteps()=>Value(oldSteps,.01,10000)*Value(asked,.04,100)/Value(actual,.01,200);
    async Task ApplyCalibration()
    {
        double n=NewSteps();if(n<.01||n>10000)throw new ArgumentException("計算結果超出有效範圍。");var s=Require();
        await s.SendAsync("M104 S0");await s.SendAsync("M92 E"+Gcode.N(n));await s.SendAsync("M500");await s.SendAsync("M503");oldSteps.Text=Gcode.N(n);SetMessage($"E={Gcode.N(n)} 已儲存；噴頭目標已關閉。請再次量測驗證。",false);
    }
    void ReadStepsFromLog(){lock(logLock){var line=logs.LastOrDefault(s=>s.Contains("Steps/mm E:"));if(line is not null)oldSteps.Text=line[(line.IndexOf("Steps/mm E:",StringComparison.Ordinal)+11)..].Trim();}}
    async void OnClosing(object? sender,WindowClosingEventArgs e)
    {
        if(closingAllowed)return;
        if(busy||runner?.Active==true){e.Cancel=true;SetMessage("請先停止工作並等待完成，再關閉視窗。",true);return;}
        e.Cancel=true;timer.Stop();busy=true;Update();
        try{if(session is not null){if(!session.Faulted)await session.SendAsync("M104 S0");await session.DisposeAsync();}}
        catch(Exception ex){AddLog("! 關閉連線："+ex.Message);}
        closingAllowed=true;Close();
    }
}
