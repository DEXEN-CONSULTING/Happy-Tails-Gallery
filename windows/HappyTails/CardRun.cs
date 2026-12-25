using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;

namespace HappyTails
{
    class Card
    {
        static readonly string[] PhotoTypes = { ".jpg", ".jpeg", ".png" };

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

        public static (List<string> Photos, int Others) Scan(string root)
        {
            var files = Directory.EnumerateFiles(Path.Combine(root, "DCIM"), "*", SearchOption.AllDirectories).Where(file => !Path.GetFileName(file).StartsWith(".")).ToList();
            var photos = files.Where(file => PhotoTypes.Contains(Path.GetExtension(file).ToLowerInvariant())).OrderBy(file => file, StringComparer.Ordinal).ToList();
            return (photos, files.Count - photos.Count);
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
                    if (!Directory.Exists(Path.Combine(drive.RootDirectory.FullName, "DCIM"))) continue;
                    var (photos, others) = Scan(drive.RootDirectory.FullName);
                    cards.Add(new Card { Drive = drive, Photos = photos, Others = others });
                }
                catch { }
            }
            return cards;
        }
    }

    class NotConnectedException : Exception { }

    enum Sent { Saved, Damaged, Failed }

    class Uploader
    {
        readonly string server;
        readonly HttpClient client = new HttpClient { Timeout = TimeSpan.FromMinutes(10) };

        public Uploader(string server, string token)
        {
            this.server = server;
            client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        }

        public async Task<HashSet<string>> Check(IEnumerable<string> hashes)
        {
            for (var attempt = 1; ; attempt++)
            {
                try { return await Ask(hashes); }
                catch (Exception error) when (attempt < 3 && !(error is NotConnectedException)) { await Task.Delay(2000 * attempt); }
            }
        }

        async Task<HashSet<string>> Ask(IEnumerable<string> hashes)
        {
            var found = new HashSet<string>();
            var all = hashes.ToList();
            for (var start = 0; start == 0 || start < all.Count; start += 300)
            {
                var body = new StringContent("hashes=" + string.Join("%0A", all.Skip(start).Take(300)), Encoding.ASCII, "application/x-www-form-urlencoded");
                var response = await client.PostAsync($"{server}/sync/check", body);
                if (response.StatusCode == HttpStatusCode.Unauthorized) throw new NotConnectedException();
                response.EnsureSuccessStatusCode();
                foreach (var line in (await response.Content.ReadAsStringAsync()).Split('\n')) if (line.Trim().Length == 64) found.Add(line.Trim().ToLowerInvariant());
            }
            return found;
        }

        public async Task<Sent> Upload(string path)
        {
            for (var attempt = 0; attempt < 3; attempt++)
            {
                if (attempt > 0) await Task.Delay(2000 * attempt);
                try
                {
                    using (var stream = File.OpenRead(path))
                    using (var form = new MultipartFormDataContent())
                    {
                        var file = new StreamContent(stream);
                        file.Headers.ContentType = new MediaTypeHeaderValue(Path.GetExtension(path).ToLowerInvariant() == ".png" ? "image/png" : "image/jpeg");
                        form.Add(file, "file", Path.GetFileName(path).Replace("\"", ""));
                        var response = await client.PostAsync($"{server}/sync/upload", form);
                        if (response.StatusCode == HttpStatusCode.Unauthorized) throw new NotConnectedException();
                        if (response.StatusCode == HttpStatusCode.BadRequest) return Sent.Damaged;
                        if (response.IsSuccessStatusCode) return Sent.Saved;
                    }
                }
                catch (NotConnectedException) { throw; }
                catch { }
            }
            return Sent.Failed;
        }

        public static string Hash(string path)
        {
            using (var sha = SHA256.Create())
            using (var stream = File.OpenRead(path)) return string.Concat(sha.ComputeHash(stream).Select(value => value.ToString("x2")));
        }
    }

    class CardResult
    {
        public int Erased;
        public int Locked;
        public int Others;
        public bool Changed;
        public List<string> Missing = new List<string>();
        public List<string> Damaged = new List<string>();
        public bool Complete => !Changed && Missing.Count == 0 && Damaged.Count == 0;
    }

    class CardRun
    {
        readonly Uploader uploader;
        public Action<string, int, int> Progress = (text, value, maximum) => { };
        public bool Hold;

        public CardRun(Uploader uploader) => this.uploader = uploader;

        static (long, DateTime) Stamp(string path)
        {
            var file = new FileInfo(path);
            return (file.Length, file.LastWriteTimeUtc);
        }

        static void StillThere(string root)
        {
            if (!Directory.Exists(Path.Combine(root, "DCIM"))) throw new IOException("The card was taken out");
        }

        public async Task<CardResult> Run(string root)
        {
            var (photos, others) = Card.Scan(root);
            var result = new CardResult { Others = others };
            var stamps = new Dictionary<string, (long, DateTime)>();
            var byPath = new Dictionary<string, string>();
            var hashes = new Dictionary<string, string>();
            var damaged = new HashSet<string>();
            for (var index = 0; index < photos.Count; index++)
            {
                var path = photos[index];
                Progress($"Reading {index + 1} of {photos.Count} from the card…", index + 1, photos.Count);
                try
                {
                    stamps[path] = Stamp(path);
                    var hash = await Task.Run(() => Uploader.Hash(path));
                    byPath[path] = hash;
                    if (!hashes.ContainsKey(hash)) hashes[hash] = path;
                }
                catch (Exception error) when (error is IOException || error is UnauthorizedAccessException) { StillThere(root); }
            }
            var present = await uploader.Check(hashes.Keys);
            var waiting = hashes.Where(entry => !present.Contains(entry.Key)).ToList();
            for (var index = 0; index < waiting.Count; index++)
            {
                Progress($"Uploading {index + 1} of {waiting.Count} to Happy Tails…", index, waiting.Count);
                var sent = await uploader.Upload(waiting[index].Value);
                if (sent == Sent.Damaged) damaged.Add(waiting[index].Key);
                if (sent == Sent.Failed)
                {
                    StillThere(root);
                    await uploader.Check(new string[0]);
                }
            }
            Progress("Checking that Happy Tails has every photo…", 1, 1);
            var confirmed = await uploader.Check(hashes.Keys);
            foreach (var path in photos)
            {
                if (!byPath.TryGetValue(path, out var hash)) result.Damaged.Add(Path.GetFileName(path));
                else if (!confirmed.Contains(hash)) (damaged.Contains(hash) ? result.Damaged : result.Missing).Add(Path.GetFileName(path));
            }
            if (!result.Complete) return result;
            while (Hold) await Task.Delay(200);
            StillThere(root);
            result.Changed = !Card.Scan(root).Photos.SequenceEqual(photos) || photos.Any(path => !File.Exists(path) || !Stamp(path).Equals(stamps[path]));
            if (result.Changed) return result;
            foreach (var path in photos)
            {
                try { File.Delete(path); result.Erased++; } catch { result.Locked++; }
            }
            return result;
        }
    }
}
