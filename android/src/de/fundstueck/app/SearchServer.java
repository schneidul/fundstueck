package de.fundstueck.app;

import android.content.Context;
import android.os.Build;
import android.os.StatFs;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.text.Normalizer;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.regex.PatternSyntaxException;

/** Kleiner, nur lokal erreichbarer Webserver: liefert die Oberfläche und führt die Suche aus. */
class SearchServer extends Thread {
    private static final String ROOT = "/storage/emulated/0";
    private final Context ctx;
    private ServerSocket socket;
    private int port;
    private final Map<String, byte[]> assets = new HashMap<String, byte[]>();

    private static final Set<String> SYSTEM_DIRS = new HashSet<String>(Arrays.asList(ROOT + "/Android"));
    private static final Set<String> SYSTEM_NAMES = new HashSet<String>(Arrays.asList(
            "Backups.backupdb", ".Trashes", ".Spotlight-V100", ".fseventsd", "$RECYCLE.BIN",
            "System Volume Information", "LOST.DIR", "Android"));
    private static final Map<String, Set<String>> KINDS = new HashMap<String, Set<String>>();

    static {
        k("bild", "jpg jpeg png gif heic heif webp tif tiff bmp svg raw cr2 cr3 nef arw dng psd ico avif");
        k("video", "mp4 mov m4v avi mkv wmv webm mpg mpeg 3gp mts");
        k("audio", "mp3 m4a aac wav aif aiff flac ogg opus wma caf mid midi amr");
        k("dokument", "pdf doc docx pages txt rtf rtfd odt md xls xlsx numbers csv ods ppt pptx key odp epub");
        k("archiv", "zip rar 7z tar gz tgz bz2 xz dmg iso pkg apk");
        k("programm", "app exe command sh py apk");
    }

    private static void k(String name, String exts) {
        KINDS.put(name, new HashSet<String>(Arrays.asList(exts.split(" "))));
    }

    SearchServer(Context ctx) {
        this.ctx = ctx;
        setDaemon(true);
        setName("Fundstueck-Server");
        for (int p = 8766; p < 8790; p++) {
            try {
                socket = new ServerSocket(p, 50, InetAddress.getByName("127.0.0.1"));
                port = p;
                break;
            } catch (IOException ignored) { }
        }
    }

    String url() { return "http://127.0.0.1:" + port + "/"; }

    @Override
    public void run() {
        if (socket == null) return;
        while (true) {
            try {
                final Socket s = socket.accept();
                Thread t = new Thread(new Runnable() {
                    public void run() { handle(s); }
                });
                t.setDaemon(true);
                t.start();
            } catch (IOException e) {
                return;
            }
        }
    }

    // ---------------------------------------------------------------- HTTP
    private void handle(Socket s) {
        try {
            s.setSoTimeout(30000);
            InputStream in = s.getInputStream();
            BufferedReader r = new BufferedReader(new InputStreamReader(in, "UTF-8"));
            String line = r.readLine();
            if (line == null) { s.close(); return; }
            String h;
            while ((h = r.readLine()) != null && h.length() > 0) { /* Kopfzeilen ignorieren */ }
            String[] parts = line.split(" ");
            String target = parts.length > 1 ? parts[1] : "/";
            String path = target;
            String query = "";
            int q = target.indexOf('?');
            if (q >= 0) { path = target.substring(0, q); query = target.substring(q + 1); }
            Map<String, List<String>> qs = parseQuery(query);
            OutputStream out = s.getOutputStream();
            s.setSoTimeout(0);
            route(path, qs, out);
            out.flush();
        } catch (Exception ignored) {
        } finally {
            try { s.close(); } catch (IOException ignored) { }
        }
    }

    private void route(String path, Map<String, List<String>> qs, OutputStream out) throws IOException {
        if (path.equals("/")) { send(out, 200, "text/html; charset=utf-8", asset("index.html")); return; }
        if (path.equals("/icon.svg")) { send(out, 200, "image/svg+xml", asset("icon.svg")); return; }
        if (path.equals("/manifest.json")) { send(out, 200, "application/manifest+json", asset("manifest.json")); return; }
        if (path.equals("/api/info")) { sendJson(out, 200, info()); return; }
        if (path.equals("/api/volumes")) { sendJson(out, 200, "{\"volumes\":" + volumesJson() + "}"); return; }
        if (path.equals("/api/search")) { search(qs, out); return; }
        if (path.equals("/api/open")) {
            MainActivity a = MainActivity.current.get();
            String p = first(qs, "p", "");
            if (a == null || !new File(p).exists()) { sendJson(out, 404, "{\"error\":\"Nicht gefunden\"}"); return; }
            a.openFile(p, first(qs, "how", "open"));
            sendJson(out, 200, "{\"ok\":true}");
            return;
        }
        if (path.equals("/api/file")) { sendFile(qs, out); return; }
        sendJson(out, 404, "{\"error\":\"Unbekannt\"}");
    }

    private byte[] asset(String name) throws IOException {
        synchronized (assets) {
            byte[] b = assets.get(name);
            if (b == null) {
                InputStream in = ctx.getAssets().open(name);
                b = readAll(in);
                in.close();
                assets.put(name, b);
            }
            return b;
        }
    }

    private static byte[] readAll(InputStream in) throws IOException {
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
        return bo.toByteArray();
    }

    private static void head(OutputStream out, int code, String type, long len) throws IOException {
        StringBuilder sb = new StringBuilder();
        sb.append("HTTP/1.0 ").append(code).append(code == 200 ? " OK" : " Error").append("\r\n");
        sb.append("Content-Type: ").append(type).append("\r\n");
        if (len >= 0) sb.append("Content-Length: ").append(len).append("\r\n");
        sb.append("Cache-Control: no-store\r\nConnection: close\r\n\r\n");
        out.write(sb.toString().getBytes("UTF-8"));
    }

    private static void send(OutputStream out, int code, String type, byte[] body) throws IOException {
        head(out, code, type, body.length);
        out.write(body);
    }

    private static void sendJson(OutputStream out, int code, String json) throws IOException {
        send(out, code, "application/json; charset=utf-8", json.getBytes("UTF-8"));
    }

    private static Map<String, List<String>> parseQuery(String q) {
        Map<String, List<String>> m = new HashMap<String, List<String>>();
        if (q.isEmpty()) return m;
        for (String kv : q.split("&")) {
            int i = kv.indexOf('=');
            String k = i >= 0 ? kv.substring(0, i) : kv;
            String v = i >= 0 ? kv.substring(i + 1) : "";
            try {
                k = URLDecoder.decode(k, "UTF-8");
                v = URLDecoder.decode(v, "UTF-8");
            } catch (Exception ignored) { }
            List<String> l = m.get(k);
            if (l == null) { l = new ArrayList<String>(); m.put(k, l); }
            l.add(v);
        }
        return m;
    }

    private static String first(Map<String, List<String>> qs, String k, String def) {
        List<String> l = qs.get(k);
        return (l == null || l.isEmpty()) ? def : l.get(0);
    }

    static String js(String s) {
        if (s == null) return "null";
        StringBuilder sb = new StringBuilder(s.length() + 2);
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20 || c == 0x2028 || c == 0x2029) sb.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.append('"').toString();
    }

    private static String nfc(String s) { return Normalizer.normalize(s, Normalizer.Form.NFC); }

    // ---------------------------------------------------------------- Infos & Laufwerke
    private String info() {
        String dev = Build.MANUFACTURER;
        if (dev != null && dev.length() > 0) dev = Character.toUpperCase(dev.charAt(0)) + dev.substring(1) + " " + Build.MODEL;
        else dev = Build.MODEL;
        return "{\"device\":" + js(dev) + ",\"platform\":\"android\",\"local\":true,\"home\":" + js(ROOT)
                + ",\"url\":\"\",\"pin\":null,\"canOpen\":true,\"canChoose\":false,\"canReveal\":false,"
                + "\"canQuit\":false,\"app\":true,\"spotlight\":false,\"version\":\"1.0\"}";
    }

    private List<String[]> volumes() {
        // [Pfad, Name, intern?]
        List<String[]> v = new ArrayList<String[]>();
        Set<String> seen = new LinkedHashSet<String>();
        if (new File(ROOT).isDirectory()) { v.add(new String[]{ROOT, "Interner Speicher", "1"}); seen.add(ROOT); }
        // SD-Karten und USB-Laufwerke
        try {
            File[] dirs = ctx.getExternalFilesDirs(null);
            if (dirs != null) for (File d : dirs) {
                if (d == null) continue;
                String p = d.getAbsolutePath();
                int i = p.indexOf("/Android/");
                if (i > 0) {
                    String root = p.substring(0, i);
                    if (!seen.contains(root)) { seen.add(root); v.add(new String[]{root, label(root), "0"}); }
                }
            }
        } catch (Exception ignored) { }
        File[] st = new File("/storage").listFiles();
        if (st != null) for (File d : st) {
            String n = d.getName();
            if (n.equals("emulated") || n.equals("self")) continue;
            String p = d.getAbsolutePath();
            if (!seen.contains(p) && d.isDirectory() && d.canRead()) { seen.add(p); v.add(new String[]{p, label(p), "0"}); }
        }
        return v;
    }

    private static String label(String root) {
        String n = root.substring(root.lastIndexOf('/') + 1);
        return "SD-Karte / USB (" + n + ")";
    }

    private String volumesJson() {
        StringBuilder sb = new StringBuilder("[");
        boolean firstItem = true;
        for (String[] v : volumes()) {
            long total = -1, free = -1;
            try {
                StatFs fs = new StatFs(v[0]);
                total = fs.getTotalBytes();
                free = fs.getAvailableBytes();
            } catch (Exception ignored) { }
            if (!firstItem) sb.append(',');
            firstItem = false;
            sb.append("{\"path\":").append(js(v[0])).append(",\"name\":").append(js(v[1]))
                    .append(",\"internal\":").append(v[2].equals("1"))
                    .append(",\"total\":").append(total < 0 ? "null" : String.valueOf(total))
                    .append(",\"free\":").append(free < 0 ? "null" : String.valueOf(free)).append('}');
        }
        return sb.append(']').toString();
    }

    // ---------------------------------------------------------------- Suche
    interface Matcher { boolean ok(String name); }

    private static Matcher matcher(final String q0, String mode, final boolean cs) {
        final int flags = cs ? 0 : (Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE);
        if (mode.equals("regex")) {
            final Pattern p = Pattern.compile(q0, flags);
            return new Matcher() { public boolean ok(String n) { return p.matcher(n).find(); } };
        }
        if (mode.equals("wildcard")) {
            String g = nfc(q0);
            if (g.indexOf('*') < 0 && g.indexOf('?') < 0) g = "*" + g + "*";
            StringBuilder rx = new StringBuilder("^");
            for (char c : g.toCharArray()) {
                if (c == '*') rx.append(".*");
                else if (c == '?') rx.append('.');
                else rx.append(Pattern.quote(String.valueOf(c)));
            }
            final Pattern p = Pattern.compile(rx.append('$').toString(), flags | Pattern.DOTALL);
            return new Matcher() { public boolean ok(String n) { return p.matcher(n).matches(); } };
        }
        final String q = cs ? nfc(q0) : nfc(q0).toLowerCase(Locale.ROOT);
        final String m = mode;
        final String[] words = q.trim().split("\\s+");
        return new Matcher() {
            public boolean ok(String n) {
                String x = cs ? n : n.toLowerCase(Locale.ROOT);
                if (m.equals("starts")) return x.startsWith(q);
                if (m.equals("ends")) return x.endsWith(q);
                if (m.equals("exact")) return x.equals(q);
                for (String w : words) if (!x.contains(w)) return false;
                return true;
            }
        };
    }

    private static String ext(String n) {
        int i = n.lastIndexOf('.');
        return i > 0 ? n.substring(i + 1).toLowerCase(Locale.ROOT) : "";
    }

    private static boolean kindOk(String kind, String name, boolean dir) {
        if (kind.equals("alles")) return true;
        if (kind.equals("ordner")) return dir;
        if (kind.equals("datei")) return !dir;
        Set<String> e = KINDS.get(kind);
        if (e == null) return true;
        return !dir && e.contains(ext(name));
    }

    private List<String> roots(String scope, String custom, List<String> vols) {
        List<String> r = new ArrayList<String>();
        if (scope.equals("drives")) {
            List<String> sorted = new ArrayList<String>();
            if (vols != null) for (String v : vols) if (v != null && new File(v).isDirectory() && !sorted.contains(v)) sorted.add(v);
            java.util.Collections.sort(sorted, new java.util.Comparator<String>() {
                public int compare(String a, String b) { return a.length() - b.length(); }
            });
            for (String v : sorted) {
                boolean nested = false;
                for (String o : r) if (v.equals(o) || v.startsWith(o + "/")) nested = true;
                if (!nested) r.add(v);
            }
            return r;
        }
        if (scope.equals("custom")) {
            if (custom != null && new File(custom.trim()).isDirectory()) r.add(custom.trim());
            return r;
        }
        if (scope.equals("all")) {
            for (String[] v : volumes()) r.add(v[0]);
            return r;
        }
        r.add(ROOT);
        return r;
    }

    private void search(Map<String, List<String>> qs, OutputStream out) throws IOException {
        String q = first(qs, "q", "").trim();
        String mode = first(qs, "mode", "contains");
        boolean cs = first(qs, "case", "0").equals("1");
        boolean hidden = first(qs, "hidden", "0").equals("1");
        boolean system = first(qs, "system", "0").equals("1");
        String kind = first(qs, "kind", "alles");
        int limit = 5000;
        double minb = 0, maxb = 0, days = 0;
        try { limit = Math.max(1, Math.min(Integer.parseInt(first(qs, "limit", "5000")), 50000)); } catch (Exception ignored) { }
        try { String v = first(qs, "min", ""); if (!v.isEmpty()) minb = Double.parseDouble(v) * 1048576; } catch (Exception ignored) { }
        try { String v = first(qs, "max", ""); if (!v.isEmpty()) maxb = Double.parseDouble(v) * 1048576; } catch (Exception ignored) { }
        try { String v = first(qs, "days", ""); if (!v.isEmpty()) days = Double.parseDouble(v); } catch (Exception ignored) { }
        long cutoff = days > 0 ? System.currentTimeMillis() - (long) (days * 86400000L) : 0;
        String scope = first(qs, "scope", "home");
        List<String> roots = roots(scope, first(qs, "path", ""), qs.get("vol"));

        if (roots.isEmpty()) {
            sendJson(out, 400, "{\"error\":" + js(scope.equals("drives") ? "Bitte mindestens ein Laufwerk auswählen." : "Diesen Ordner gibt es nicht.") + "}");
            return;
        }
        if (q.isEmpty() && kind.equals("alles") && minb == 0 && maxb == 0 && cutoff == 0) {
            sendJson(out, 400, "{\"error\":\"Bitte einen Suchbegriff oder Filter eingeben.\"}");
            return;
        }
        Matcher match;
        try {
            match = q.isEmpty() ? new Matcher() { public boolean ok(String n) { return true; } } : matcher(q, mode, cs);
        } catch (PatternSyntaxException e) {
            sendJson(out, 400, "{\"error\":" + js("Ungültiger regulärer Ausdruck: " + e.getDescription()) + "}");
            return;
        }

        head(out, 200, "application/x-ndjson; charset=utf-8", -1);
        long t0 = System.currentTimeMillis(), last = t0;
        StringBuilder batch = new StringBuilder();
        int inBatch = 0, found = 0, seen = 0, dirsDone = 0;
        boolean limited = false;
        String cur = "";
        StringBuilder rootsJs = new StringBuilder("[");
        for (int i = 0; i < roots.size(); i++) rootsJs.append(i > 0 ? "," : "").append(js(roots.get(i)));
        line(out, "{\"start\":true,\"engine\":\"walk\",\"roots\":" + rootsJs + "]}");

        ArrayDeque<File> queue = new ArrayDeque<File>();
        for (String r : roots) queue.add(new File(r));
        outer:
        while (!queue.isEmpty()) {
            File d = queue.poll();
            cur = d.getAbsolutePath();
            dirsDone++;
            File[] list = d.listFiles();
            if (list == null) continue;
            for (File f : list) {
                String name = f.getName();
                if (!hidden && name.startsWith(".")) continue;
                boolean isDir = f.isDirectory();
                seen++;
                String nn = nfc(name);
                if (match.ok(nn) && kindOk(kind, nn, isDir)) {
                    long size = isDir ? -1 : f.length();
                    long mt = f.lastModified();
                    boolean ok = true;
                    if (minb > 0 || maxb > 0) {
                        if (size < 0 || (minb > 0 && size < minb) || (maxb > 0 && size > maxb)) ok = false;
                    }
                    if (ok && cutoff > 0 && mt < cutoff) ok = false;
                    if (ok) {
                        if (inBatch > 0) batch.append(',');
                        batch.append("{\"p\":").append(js(nfc(f.getAbsolutePath()))).append(",\"n\":").append(js(nn))
                                .append(",\"d\":").append(isDir).append(",\"s\":").append(size < 0 ? "null" : String.valueOf(size))
                                .append(",\"m\":").append(mt > 0 ? String.valueOf(mt / 1000) : "null").append('}');
                        inBatch++;
                        found++;
                        if (found >= limit) { limited = true; break outer; }
                    }
                }
                if (isDir) {
                    String p = f.getAbsolutePath();
                    if (!system && (SYSTEM_DIRS.contains(p) || SYSTEM_NAMES.contains(name))) { /* überspringen */ }
                    else queue.add(f);
                }
                long now = System.currentTimeMillis();
                if ((inBatch > 0 && (now - last > 200 || inBatch >= 400)) || now - last > 500) {
                    line(out, "{\"r\":[" + batch + "],\"seen\":" + seen + ",\"dirs\":" + dirsDone + ",\"cur\":" + js(cur) + "}");
                    batch.setLength(0);
                    inBatch = 0;
                    last = now;
                }
            }
        }
        double secs = (System.currentTimeMillis() - t0) / 1000.0;
        line(out, "{\"r\":[" + batch + "],\"seen\":" + seen + ",\"dirs\":" + dirsDone + ",\"done\":true,\"limited\":" + limited
                + ",\"secs\":" + String.format(Locale.ROOT, "%.2f", secs) + "}");
    }

    private static void line(OutputStream out, String s) throws IOException {
        out.write((s + "\n").getBytes("UTF-8"));
        out.flush();
    }

    // ---------------------------------------------------------------- Datei ausliefern
    private void sendFile(Map<String, List<String>> qs, OutputStream out) throws IOException {
        File f = new File(first(qs, "p", ""));
        if (!f.isFile()) { sendJson(out, 404, "{\"error\":\"Datei nicht gefunden\"}"); return; }
        FileInputStream in;
        try { in = new FileInputStream(f); } catch (IOException e) { sendJson(out, 403, "{\"error\":\"Kein Zugriff\"}"); return; }
        try {
            head(out, 200, FileShareProvider.mimeOf(f.getName()), f.length());
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        } finally {
            in.close();
        }
    }
}
