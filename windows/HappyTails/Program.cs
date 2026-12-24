using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Security.Cryptography;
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
        public static readonly string[] PhotoTypes = { ".jpg", ".jpeg", ".png" };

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

    class Card
    {
        public DriveInfo Drive;
        public List<string> Photos;
        public int Others;

        public string Root => Drive.RootDirectory.FullName;

        public override string ToString()
        {
            var label = "";
            try { label = Drive.VolumeLabel; } catch { }
            return $"{Root.TrimEnd('\\')}  {(label == "" ? "Camera card" : label)}  ·  {Photos.Count} photo{(Photos.Count == 1 ? "" : "s")}";
        }

        public static List<Card> Find()
        {
            var system = Path.GetPathRoot(Environment.SystemDirectory);
            var cards = new List<Card>();
            foreach (var drive in DriveInfo.GetDrives())
            {
                try
                {
                    if (!drive.IsReady || string.Equals(drive.RootDirectory.FullName, system, StringComparison.OrdinalIgnoreCase) || drive.DriveType == DriveType.Network || drive.DriveType == DriveType.CDRom) continue;
                    var camera = Path.Combine(drive.RootDirectory.FullName, "DCIM");
                    if (!Directory.Exists(camera)) continue;
                    var files = Directory.EnumerateFiles(camera, "*", SearchOption.AllDirectories).Where(file => !Path.GetFileName(file).StartsWith(".")).ToList();
                    var photos = files.Where(file => Program.PhotoTypes.Contains(Path.GetExtension(file).ToLowerInvariant())).OrderBy(file => file).ToList();
                    cards.Add(new Card { Drive = drive, Photos = photos, Others = files.Count - photos.Count });
                }
                catch { }
            }
            return cards;
        }
    }

    class Uploader
    {
        readonly Settings settings;
        readonly HttpClient client = new HttpClient { Timeout = TimeSpan.FromMinutes(10) };

        public Uploader(Settings settings)
        {
            this.settings = settings;
            client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", settings.Token);
        }

        public async Task<HashSet<string>> Check(IEnumerable<string> hashes)
        {
            var found = new HashSet<string>();
            foreach (var batch in hashes.Select((hash, index) => (hash, index)).GroupBy(item => item.index / 300, item => item.hash))
            {
                var body = new StringContent("hashes=" + string.Join("%0A", batch), Encoding.ASCII, "application/x-www-form-urlencoded");
                var response = await client.PostAsync($"{settings.Server}/sync/check", body);
                if (response.StatusCode == HttpStatusCode.Unauthorized) throw new UnauthorizedAccessException();
                response.EnsureSuccessStatusCode();
                foreach (var line in (await response.Content.ReadAsStringAsync()).Split('\n')) if (line.Trim().Length == 64) found.Add(line.Trim().ToLowerInvariant());
            }
            return found;
        }

        public async Task<bool> Upload(string path)
        {
            for (var attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    using (var stream = File.OpenRead(path))
                    using (var form = new MultipartFormDataContent())
                    {
                        var file = new StreamContent(stream);
                        file.Headers.ContentType = new MediaTypeHeaderValue(Path.GetExtension(path).ToLowerInvariant() == ".png" ? "image/png" : "image/jpeg");
                        form.Add(file, "file", Path.GetFileName(path).Replace("\"", ""));
                        var response = await client.PostAsync($"{settings.Server}/sync/upload", form);
                        if (response.StatusCode == HttpStatusCode.Unauthorized) throw new UnauthorizedAccessException();
                        if (response.IsSuccessStatusCode) return true;
                    }
                }
                catch (UnauthorizedAccessException) { throw; }
                catch { }
                await Task.Delay(2000 * (attempt + 1));
            }
            return false;
        }

        public static string Hash(string path)
        {
            using (var sha = SHA256.Create())
            using (var stream = File.OpenRead(path)) return string.Concat(sha.ComputeHash(stream).Select(value => value.ToString("x2")));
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
            menu.Items.Add("Quit", null, (sender, args) => { icon.Visible = false; Application.Exit(); });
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
            else window.Reload(true);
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
                await new Uploader(settings).Check(new string[0]);
                settings.Save();
                Refresh();
                icon.ShowBalloonTip(5000, "Happy Tails is connected", "Put in a camera card and it shows up here.", ToolTipIcon.Info);
                if (Card.Find().Any()) ShowCards();
            }
            catch (UnauthorizedAccessException) { icon.ShowBalloonTip(6000, "Happy Tails", "That link was already used or the PC was disconnected. Add the PC again on the Computer sync page.", ToolTipIcon.Warning); }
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

        public CardWindow(NotifyIcon icon)
        {
            this.icon = icon;
            Text = "Happy Tails · Camera card";
            Icon = Program.AppIcon(32);
            Font = new Font("Segoe UI", 10f);
            Width = 540;
            Height = 360;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            var title = new Label { Text = "Pick the camera card", Left = 16, Top = 14, Width = 490, Height = 28, Font = new Font("Segoe UI Semibold", 13f) };
            var hint = new Label { Text = "Its photos go up to Happy Tails, and only the photos Happy Tails confirms it has are erased from the card.", Left = 16, Top = 44, Width = 490, Height = 42, ForeColor = Color.DimGray };
            list.SetBounds(16, 92, 490, 90);
            list.IntegralHeight = false;
            progress.SetBounds(16, 192, 490, 14);
            message.SetBounds(16, 212, 490, 54);
            upload.Text = "Upload and empty the card";
            upload.SetBounds(276, 268, 230, 38);
            upload.BackColor = Color.FromArgb(47, 74, 60);
            upload.ForeColor = Color.White;
            upload.FlatStyle = FlatStyle.Flat;
            upload.Click += async (sender, args) => await Run();
            list.SelectedIndexChanged += (sender, args) => upload.Enabled = !busy && list.SelectedItem is Card card && card.Photos.Count > 0;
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

        async Task Run()
        {
            if (!(list.SelectedItem is Card card) || busy) return;
            busy = true;
            upload.Enabled = list.Enabled = false;
            var uploader = new Uploader(Settings.Load());
            try
            {
                var hashes = new Dictionary<string, string>();
                var byPath = new Dictionary<string, string>();
                progress.Maximum = Math.Max(1, card.Photos.Count);
                for (var index = 0; index < card.Photos.Count; index++)
                {
                    message.Text = $"Reading {index + 1} of {card.Photos.Count} from the card…";
                    progress.Value = index + 1;
                    var path = card.Photos[index];
                    var hash = await Task.Run(() => Uploader.Hash(path));
                    byPath[path] = hash;
                    if (!hashes.ContainsKey(hash)) hashes[hash] = path;
                }
                var present = await uploader.Check(hashes.Keys);
                var waiting = hashes.Where(entry => !present.Contains(entry.Key)).ToList();
                progress.Value = 0;
                progress.Maximum = Math.Max(1, waiting.Count);
                for (var index = 0; index < waiting.Count; index++)
                {
                    message.Text = $"Uploading {index + 1} of {waiting.Count} to Happy Tails…";
                    await uploader.Upload(waiting[index].Value);
                    progress.Value = index + 1;
                }
                message.Text = "Checking that Happy Tails has every photo…";
                var confirmed = await uploader.Check(hashes.Keys);
                var erased = 0;
                var kept = 0;
                foreach (var path in card.Photos)
                {
                    if (!confirmed.Contains(byPath[path])) continue;
                    try { File.Delete(path); erased++; } catch { kept++; }
                }
                var missing = hashes.Count - confirmed.Intersect(hashes.Keys).Count();
                var parts = new List<string> { $"{erased} photo{(erased == 1 ? "" : "s")} are in Happy Tails and erased from the card." };
                if (missing > 0) parts.Add($"{missing} couldn't upload, so they stay on the card. Try again in a moment.");
                if (kept > 0) parts.Add($"{kept} are protected on the camera, so they stay on the card.");
                if (card.Others > 0) parts.Add($"{card.Others} other file{(card.Others == 1 ? "" : "s")}, like videos, stay on the card.");
                message.Text = string.Join(" ", parts);
                icon.ShowBalloonTip(6000, missing == 0 ? "The camera card is done" : "Some photos are still on the card", parts[0] + (missing == 0 ? " You can take the card out." : ""), missing == 0 ? ToolTipIcon.Info : ToolTipIcon.Warning);
            }
            catch (UnauthorizedAccessException) { message.Text = "This PC isn't connected anymore. Connect it again from the Happy Tails menu next to the clock. Nothing was erased."; }
            catch (Exception) { message.Text = "Can't reach Happy Tails right now, or the card was taken out. Nothing that wasn't uploaded was erased."; }
            finally
            {
                busy = false;
                list.Enabled = true;
                progress.Value = 0;
                var done = message.Text;
                Reload(true);
                message.Text = done;
            }
        }
    }
}
