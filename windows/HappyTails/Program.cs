using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

namespace HappyTails
{
    static class Program
    {
        public static readonly string DataFolder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "Happy Tails");
        public static readonly string InstallFolder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Happy Tails");
        public static readonly string InstalledExe = Path.Combine(InstallFolder, "HappyTails.exe");

        [STAThread]
        static void Main(string[] args)
        {
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            Directory.CreateDirectory(DataFolder);
            var link = args.FirstOrDefault(arg => arg.StartsWith("happytails:", StringComparison.OrdinalIgnoreCase)) ?? "";
            var running = Process.GetCurrentProcess().MainModule.FileName;
            if (!string.Equals(Path.GetFullPath(running), Path.GetFullPath(InstalledExe), StringComparison.OrdinalIgnoreCase))
            {
                foreach (var old in Process.GetProcessesByName("HappyTails").Where(process => process.Id != Process.GetCurrentProcess().Id))
                {
                    try { old.Kill(); old.WaitForExit(5000); } catch { }
                }
                Directory.CreateDirectory(InstallFolder);
                File.Copy(running, InstalledExe, true);
                Install();
                Process.Start(InstalledExe, link == "" ? "--welcome" : $"\"{link}\"");
                return;
            }
            using (var mutex = new Mutex(true, "DexenHappyTailsCameraCard", out var first))
            {
                if (!first)
                {
                    File.WriteAllText(Path.Combine(DataFolder, "open.txt"), link);
                    return;
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new Tray(link, args.Contains("--welcome")));
            }
        }

        static void Install()
        {
            using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Classes\happytails"))
            {
                key.SetValue("", "URL:Happy Tails");
                key.SetValue("URL Protocol", "");
                using (var icon = key.CreateSubKey("DefaultIcon")) icon.SetValue("", $"\"{InstalledExe}\",0");
                using (var command = key.CreateSubKey(@"shell\open\command")) command.SetValue("", $"\"{InstalledExe}\" \"%1\"");
            }
            using (var run = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run")) run.SetValue("Happy Tails", $"\"{InstalledExe}\"");
            try
            {
                var shortcut = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Happy Tails.lnk");
                var shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                var link = shell.GetType().InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, shell, new object[] { shortcut });
                link.GetType().InvokeMember("TargetPath", System.Reflection.BindingFlags.SetProperty, null, link, new object[] { InstalledExe });
                link.GetType().InvokeMember("Description", System.Reflection.BindingFlags.SetProperty, null, link, new object[] { "Upload camera cards to Happy Tails" });
                link.GetType().InvokeMember("Save", System.Reflection.BindingFlags.InvokeMethod, null, link, null);
            }
            catch { }
        }

        public static Icon AppIcon(int size)
        {
            using (var stream = typeof(Program).Assembly.GetManifestResourceStream("HappyTails.ico")) return new Icon(stream, size, size);
        }
    }

    class Settings
    {
        static string File => Path.Combine(Program.DataFolder, "settings.txt");

        public string Server = "";
        public string Token = "";
        public bool Connected => Server != "" && Token != "";

        public static Settings Load()
        {
            var settings = new Settings();
            if (!System.IO.File.Exists(File)) return settings;
            foreach (var line in System.IO.File.ReadAllLines(File))
            {
                var parts = line.Split(new[] { '=' }, 2);
                if (parts.Length != 2) continue;
                if (parts[0] == "server") settings.Server = parts[1];
                if (parts[0] == "token") settings.Token = parts[1];
            }
            return settings;
        }

        public void Save() => System.IO.File.WriteAllLines(File, new[] { $"server={Server}", $"token={Token}" });

        public static Settings FromLink(string link)
        {
            var query = link.Contains("?") ? link.Substring(link.IndexOf('?') + 1) : "";
            var values = query.Split('&').Select(part => part.Split(new[] { '=' }, 2)).Where(part => part.Length == 2).ToDictionary(part => part[0], part => Uri.UnescapeDataString(part[1].Replace("+", " ")));
            if (!link.StartsWith("happytails://", StringComparison.OrdinalIgnoreCase) || !values.TryGetValue("server", out var server) || !values.TryGetValue("token", out var token) || token == "") return null;
            if (!server.StartsWith("https://") && !server.StartsWith("http://")) return null;
            return new Settings { Server = server.TrimEnd('/'), Token = token };
        }
    }

    class Tray : ApplicationContext
    {
        readonly NotifyIcon icon = new NotifyIcon();
        readonly ToolStripMenuItem status = new ToolStripMenuItem("Starting…") { Enabled = false };
        readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 3000 };
        HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        CardWindow window;

        public Tray(string link, bool welcome)
        {
            var menu = new ContextMenuStrip();
            menu.Items.Add(status);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Upload a camera card…", null, (sender, args) => ShowCards());
            menu.Items.Add("Connect to Happy Tails…", null, (sender, args) => AskForLink());
            menu.Items.Add("Open Happy Tails", null, (sender, args) => { var settings = Settings.Load(); if (settings.Connected) Process.Start(settings.Server); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Quit", null, (sender, args) => Quit());
            icon.Icon = Program.AppIcon(16);
            icon.Text = "Happy Tails";
            icon.ContextMenuStrip = menu;
            icon.Visible = true;
            icon.MouseClick += (sender, args) => { if (args.Button == MouseButtons.Left) ShowCards(); };
            seen = new HashSet<string>(Card.Find().Select(card => card.Root), StringComparer.OrdinalIgnoreCase);
            timer.Tick += (sender, args) => Tick();
            timer.Start();
            if (link != "") Connect(link);
            else if (!Settings.Load().Connected) AskForLink();
            else if (welcome) icon.ShowBalloonTip(5000, "Happy Tails is ready", "Put in a camera card and it shows up here. Happy Tails stays next to the clock.", ToolTipIcon.Info);
            Refresh();
        }

        void Quit()
        {
            var busy = window != null && !window.IsDisposed && window.Busy;
            if (busy)
            {
                window.Hold(true);
                if (MessageBox.Show("Happy Tails is still uploading a camera card. If you quit now, nothing will be erased from it. Quit anyway?", "Happy Tails", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) { window.Hold(false); return; }
            }
            icon.Visible = false;
            Application.Exit();
        }

        void Refresh()
        {
            status.Text = Settings.Load().Connected ? "Connected · put in a camera card" : "Not connected yet";
        }

        void Tick()
        {
            var open = Path.Combine(Program.DataFolder, "open.txt");
            if (File.Exists(open))
            {
                var link = File.ReadAllText(open).Trim();
                File.Delete(open);
                if (link != "") Connect(link); else ShowCards();
            }
            var roots = new HashSet<string>(DriveInfo.GetDrives().Where(drive => { try { return drive.IsReady && Directory.Exists(Path.Combine(drive.RootDirectory.FullName, "DCIM")); } catch { return false; } }).Select(drive => drive.RootDirectory.FullName), StringComparer.OrdinalIgnoreCase);
            var added = roots.Except(seen).ToList();
            var changed = !roots.SetEquals(seen);
            seen = roots;
            if (added.Any() && Settings.Load().Connected) ShowCards();
            else if (changed && window != null && !window.IsDisposed) window.Reload(false);
        }

        void ShowCards()
        {
            if (!Settings.Load().Connected) { AskForLink(); return; }
            if (window == null || window.IsDisposed)
            {
                window = new CardWindow(icon);
                window.Show();
            }
            else
            {
                window.Reload(window.Visible);
                window.Show();
            }
            window.WindowState = FormWindowState.Normal;
            window.Activate();
        }

        void AskForLink()
        {
            using (var form = new Form { Text = "Connect Happy Tails", Width = 520, Height = 230, FormBorderStyle = FormBorderStyle.FixedDialog, MaximizeBox = false, MinimizeBox = false, StartPosition = FormStartPosition.CenterScreen, Icon = Program.AppIcon(32), Font = new Font("Segoe UI", 10f) })
            {
                var text = new Label { Text = "In Happy Tails, open the menu, then Crew and settings, then Computer sync. Add this PC and click Connect this computer. Or paste the connection link here:", Left = 16, Top = 14, Width = 470, Height = 60 };
                var box = new TextBox { Left = 16, Top = 80, Width = 470 };
                var error = new Label { Left = 16, Top = 110, Width = 470, Height = 22, ForeColor = Color.Firebrick };
                var ok = new Button { Text = "Connect", Left = 386, Top = 140, Width = 100, Height = 32 };
                ok.Click += (sender, args) =>
                {
                    if (Settings.FromLink(box.Text.Trim()) == null) { error.Text = "That link doesn't look right. Copy it again from the Computer sync page."; return; }
                    form.DialogResult = DialogResult.OK;
                };
                form.AcceptButton = ok;
                form.Controls.AddRange(new Control[] { text, box, error, ok });
                if (form.ShowDialog() == DialogResult.OK) Connect(box.Text.Trim());
            }
        }

        async void Connect(string link)
        {
            var settings = Settings.FromLink(link);
            if (settings == null) { icon.ShowBalloonTip(5000, "Happy Tails", "That connection link doesn't look right. Copy it again from the Computer sync page.", ToolTipIcon.Warning); return; }
            try
            {
                await new Uploader(settings.Server, settings.Token).Check(new string[0]);
                settings.Save();
                Refresh();
                icon.ShowBalloonTip(5000, "Happy Tails is connected", "Put in a camera card and it shows up here.", ToolTipIcon.Info);
                if (Card.Find().Any()) ShowCards();
            }
            catch (NotConnectedException) { icon.ShowBalloonTip(6000, "Happy Tails", "That link was already used or the PC was disconnected. Add the PC again on the Computer sync page.", ToolTipIcon.Warning); }
            catch { icon.ShowBalloonTip(6000, "Happy Tails", "Can't reach Happy Tails right now. Check the internet and try again.", ToolTipIcon.Warning); }
        }
    }

    class CardWindow : Form
    {
        readonly NotifyIcon icon;
        readonly ListBox list = new ListBox();
        readonly Label message = new Label();
        readonly ProgressBar progress = new ProgressBar();
        readonly Button upload = new Button();
        bool busy;
        CardRun run;

        public bool Busy => busy;

        public void Hold(bool hold)
        {
            if (run != null) run.Hold = hold;
        }

        public CardWindow(NotifyIcon icon)
        {
            this.icon = icon;
            Text = "Happy Tails · Camera card";
            Icon = Program.AppIcon(32);
            Font = new Font("Segoe UI", 10f);
            Width = 540;
            Height = 430;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            var title = new Label { Text = "Pick the camera card", Left = 16, Top = 14, Width = 490, Height = 28, Font = new Font("Segoe UI Semibold", 13f) };
            var hint = new Label { Text = "Photos go straight from the card to Happy Tails. Nothing is copied to this PC. The card is emptied only when every photo is confirmed.", Left = 16, Top = 44, Width = 490, Height = 44, ForeColor = Color.DimGray };
            list.SetBounds(16, 92, 490, 90);
            list.IntegralHeight = false;
            progress.SetBounds(16, 192, 490, 14);
            message.SetBounds(16, 212, 490, 116);
            upload.Text = "Upload and empty the card";
            upload.SetBounds(276, 338, 230, 38);
            upload.BackColor = Color.FromArgb(47, 74, 60);
            upload.ForeColor = Color.White;
            upload.FlatStyle = FlatStyle.Flat;
            upload.Click += async (sender, args) => await Run();
            list.SelectedIndexChanged += (sender, args) => upload.Enabled = !busy && list.SelectedItem is Card card && card.Photos.Count > 0;
            FormClosing += (sender, args) =>
            {
                if (!busy || args.CloseReason != CloseReason.UserClosing) return;
                args.Cancel = true;
                Hide();
                icon.ShowBalloonTip(5000, "Happy Tails is still uploading", "Leave the card in. Click the Happy Tails icon next to the clock to see how it's going.", ToolTipIcon.Info);
            };
            Controls.AddRange(new Control[] { title, hint, list, progress, message, upload });
            Reload(true);
        }

        public void Reload(bool always)
        {
            if (busy) return;
            var cards = Card.Find();
            var now = string.Join("|", cards.Select(card => card.ToString()));
            var before = string.Join("|", list.Items.Cast<Card>().Select(card => card.ToString()));
            if (!always && now == before) return;
            var picked = (list.SelectedItem as Card)?.Root;
            list.Items.Clear();
            foreach (var card in cards) list.Items.Add(card);
            if (cards.Count == 0) { message.Text = "No camera card found. Put the SD card in and it shows up here."; upload.Enabled = false; return; }
            list.SelectedIndex = Math.Max(0, cards.FindIndex(card => card.Root == picked));
            message.Text = cards.Count == 1 ? "" : "Pick the card you want to upload.";
        }

        static string Count(int number) => $"{number} photo{(number == 1 ? "" : "s")}";

        static string Names(List<string> names) => string.Join(", ", names.Take(3)) + (names.Count > 3 ? "…" : "");

        static string Describe(CardResult result)
        {
            var parts = new List<string>();
            if (result.Missing.Count > 0) parts.Add($"{Count(result.Missing.Count)} didn't make it to Happy Tails ({Names(result.Missing)}), so nothing was erased. Try again in a moment: it continues where it left off.");
            if (result.Damaged.Count > 0) parts.Add($"{Count(result.Damaged.Count)} {(result.Damaged.Count == 1 ? "is" : "are")} damaged or unreadable ({Names(result.Damaged)}){(result.Missing.Count == 0 ? ", so nothing was erased" : "")}. Take {(result.Damaged.Count == 1 ? "it" : "them")} off the card by hand, then try again.");
            if (result.Changed) parts.Add("The card changed while uploading, so nothing was erased. Try again: it continues where it left off.");
            if (result.Complete) parts.Add($"{Count(result.Erased)} {(result.Erased == 1 ? "is" : "are")} in Happy Tails and erased from the card.");
            if (result.Locked > 0) parts.Add($"{Count(result.Locked)} {(result.Locked == 1 ? "is" : "are")} in Happy Tails but protected, so {(result.Locked == 1 ? "it stays" : "they stay")} on the card.");
            if (result.Others > 0) parts.Add($"{result.Others} other file{(result.Others == 1 ? " stays" : "s, like videos, stay")} on the card.");
            return string.Join(" ", parts);
        }

        async Task Run()
        {
            if (!(list.SelectedItem is Card card) || busy) return;
            busy = true;
            upload.Enabled = list.Enabled = false;
            var title = "Nothing was erased from the card";
            var tip = ToolTipIcon.Warning;
            var detail = "Open Happy Tails next to the clock to see why.";
            try
            {
                var settings = Settings.Load();
                run = new CardRun(new Uploader(settings.Server, settings.Token))
                {
                    Progress = (text, value, maximum) =>
                    {
                        message.Text = text;
                        progress.Value = 0;
                        progress.Maximum = Math.Max(1, maximum);
                        progress.Value = Math.Min(value, progress.Maximum);
                    }
                };
                var result = await run.Run(card.Root);
                message.Text = Describe(result);
                if (result.Complete)
                {
                    title = result.Locked == 0 ? "The camera card is done" : "Some photos are still on the card";
                    tip = result.Locked == 0 ? ToolTipIcon.Info : ToolTipIcon.Warning;
                    detail = $"{Count(result.Erased)} erased from the card." + (result.Locked == 0 ? " You can take the card out." : "");
                }
            }
            catch (NotConnectedException) { message.Text = "This PC isn't connected anymore. Connect it again from the Happy Tails menu next to the clock. Nothing was erased."; }
            catch (Exception) { message.Text = "Can't reach Happy Tails right now, or the card was taken out. Nothing was erased. Try again in a moment: it continues where it left off."; }
            finally
            {
                busy = false;
                run = null;
                list.Enabled = true;
                progress.Value = 0;
                var done = message.Text;
                Reload(true);
                message.Text = done;
            }
            icon.ShowBalloonTip(6000, title, detail, tip);
        }
    }
}
