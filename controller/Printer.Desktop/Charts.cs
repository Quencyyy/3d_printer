using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Printer.Core;
namespace Printer.Desktop;
public sealed class TemperatureChart:Control
{
    public List<Telemetry> Points {get;}=[];
    public override void Render(DrawingContext ctx)
    {
        base.Render(ctx);double w=Bounds.Width,h=Bounds.Height; if(w<20||h<20)return;
        var grid=new Pen(new SolidColorBrush(Color.Parse("#26364A")),1);
        for(int i=0;i<4;i++){double y=10+(h-20)*i/3;ctx.DrawLine(grid,new(0,y),new(w,y));}
        if(Points.Count<2)return;var data=Points.TakeLast(180).ToArray();var from=data[^1].At.AddMinutes(-3);
        Point P(Telemetry t,double v)=>new(Math.Clamp((t.At-from).TotalSeconds/180,0,1)*w, h-10-Math.Clamp(v/250,0,1)*(h-20));
        for(int i=1;i<data.Length;i++)
        {
            ctx.DrawLine(new Pen(new SolidColorBrush(Color.Parse("#566B82")),1.5),P(data[i-1],data[i-1].Target),P(data[i],data[i].Target));
            ctx.DrawLine(new Pen(new SolidColorBrush(Color.Parse("#43D9B0")),2),P(data[i-1],data[i-1].Temperature),P(data[i],data[i].Temperature));
        }
    }
}
public sealed class BedPreview:Control
{
    public PrintJob? Job {get;set;}
    public MachineProfile Profile {get;set;}=new();
    public int Completed {get;set;}
    public override void Render(DrawingContext ctx)
    {
        base.Render(ctx);double w=Bounds.Width,h=Bounds.Height;if(w<40||h<40)return;
        double scale=Math.Min((w-40)/Profile.Width,(h-40)/Profile.Depth),left=(w-Profile.Width*scale)/2,top=(h-Profile.Depth*scale)/2;
        Point P(double x,double y)=>new(left+x*scale,top+(Profile.Depth-y)*scale);
        ctx.DrawRectangle(new SolidColorBrush(Color.Parse("#101B29")),new Pen(new SolidColorBrush(Color.Parse("#38506A")),1),new Rect(left,top,Profile.Width*scale,Profile.Depth*scale));
        var grid=new Pen(new SolidColorBrush(Color.Parse("#22354A")),1);
        for(double x=10;x<Profile.Width;x+=10)ctx.DrawLine(grid,P(x,0),P(x,Profile.Depth));
        for(double y=10;y<Profile.Depth;y+=10)ctx.DrawLine(grid,P(0,y),P(Profile.Width,y));
        if(Job is not null)
        {
            // Limit rendering cost; preflight still examines every command.
            int stride=Math.Max(1,(int)Math.Ceiling(Job.Segments.Count/20000.0));
            for(int i=0;i<Job.Segments.Count;i+=stride)
            {
                var s=Job.Segments[i];string color=s.CommandIndex<Completed?"#43D9B0":s.Extruding?"#F4B56A":"#35465C";
                ctx.DrawLine(new Pen(new SolidColorBrush(Color.Parse(color)),s.Extruding?1.8:.8),P(s.X1,s.Y1),P(s.X2,s.Y2));
            }
        }
        ctx.DrawEllipse(new SolidColorBrush(Color.Parse("#F4B56A")),null,P(0,0),3,3);
    }
}
