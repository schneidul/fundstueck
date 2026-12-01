package de.fundstueck.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.view.View;
import android.view.Window;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import java.io.File;
import java.lang.ref.WeakReference;

public class MainActivity extends Activity {
    static WeakReference<MainActivity> current = new WeakReference<MainActivity>(null);
    private static SearchServer server;
    private WebView web;
    private boolean askedOnce = false;
    private boolean hadAccess = false;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        current = new WeakReference<MainActivity>(this);
        Window w = getWindow();
        w.setStatusBarColor(0xFF5E1A2B);
        w.setNavigationBarColor(0xFF4A1220);

        if (server == null) {
            server = new SearchServer(getApplicationContext());
            server.start();
        }

        web = new WebView(this);
        web.setBackgroundColor(0xFFFBF7F6);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setMediaPlaybackRequiresUserGesture(true);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url.startsWith("http://127.0.0.1:")) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))); } catch (Exception ignored) { }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        setContentView(web);
        hadAccess = hasAccess();
        web.loadUrl(server.url());
    }

    @Override
    protected void onResume() {
        super.onResume();
        current = new WeakReference<MainActivity>(this);
        boolean ok = hasAccess();
        if (!ok && !askedOnce) {
            askedOnce = true;
            askForAccess();
        } else if (ok && !hadAccess) {
            web.reload();
        }
        hadAccess = ok;
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    // ---------------------------------------------------------------- Speicherzugriff
    boolean hasAccess() {
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                Object r = Environment.class.getMethod("isExternalStorageManager").invoke(null);
                return Boolean.TRUE.equals(r);
            } catch (Exception e) {
                return false;
            }
        }
        return checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED;
    }

    private void askForAccess() {
        new AlertDialog.Builder(this)
                .setTitle("Zugriff auf alle Dateien")
                .setMessage("Damit Fundstück dein ganzes Handy, die SD-Karte und angeschlossene USB-Festplatten durchsuchen kann, braucht es die Berechtigung „Zugriff auf alle Dateien“.\n\nFundstück hat keinen Internetzugang zu fremden Servern – deine Dateien bleiben auf dem Handy.")
                .setPositiveButton("Erlauben", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) { openAccessSettings(); }
                })
                .setNegativeButton("Später", null)
                .show();
    }

    void openAccessSettings() {
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                startActivity(new Intent("android.settings.MANAGE_APP_ALL_FILES_ACCESS_PERMISSION",
                        Uri.parse("package:" + getPackageName())));
            } catch (ActivityNotFoundException e) {
                startActivity(new Intent("android.settings.MANAGE_ALL_FILES_ACCESS_PERMISSION"));
            }
        } else {
            requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE}, 1);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        if (hasAccess() && web != null) web.reload();
    }

    // ---------------------------------------------------------------- Öffnen / Teilen
    void openFile(final String path, final String how) {
        runOnUiThread(new Runnable() {
            public void run() {
                File f = new File(path);
                if (!f.isFile()) {
                    Toast.makeText(MainActivity.this, "Ordner können nicht direkt geöffnet werden", Toast.LENGTH_SHORT).show();
                    return;
                }
                Uri uri = FileShareProvider.uriFor(f);
                String mime = FileShareProvider.mimeOf(f.getName());
                Intent i;
                if ("share".equals(how)) {
                    i = new Intent(Intent.ACTION_SEND);
                    i.setType(mime);
                    i.putExtra(Intent.EXTRA_STREAM, uri);
                    i.putExtra(Intent.EXTRA_SUBJECT, f.getName());
                } else {
                    i = new Intent(Intent.ACTION_VIEW);
                    i.setDataAndType(uri, mime);
                }
                i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                try {
                    startActivity(Intent.createChooser(i, "share".equals(how) ? "Teilen mit …" : "Öffnen mit …"));
                } catch (ActivityNotFoundException e) {
                    Toast.makeText(MainActivity.this, "Keine App zum Öffnen gefunden", Toast.LENGTH_SHORT).show();
                }
            }
        });
    }
}
