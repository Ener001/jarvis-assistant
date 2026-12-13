package app.kav;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.GeolocationPermissions;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import static app.kav.KavService.t;

/**
 * The Kav app: the PC's call screen in a WebView (same page as in the browser), paired once, plus a bridge
 * (window.KavNative) for what the browser lacks here: speech recognition and the phone's voice for offline mode,
 * and the background-listening setting.
 */
public class MainActivity extends Activity {
    private WebView web;
    private TextToSpeech tts;
    private boolean ttsReady;
    private SpeechRecognizer recognizer;
    private boolean loaded;
    private android.webkit.ValueCallback<Uri[]> fileCb;    // the page's 📷 (photo for Kav)

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().setStatusBarColor(Color.parseColor("#05070d"));
        getWindow().setNavigationBarColor(Color.parseColor("#05070d"));
        handlePairIntent(getIntent());
        askPermissions();
        tts = new TextToSpeech(this, status -> ttsReady = status == TextToSpeech.SUCCESS);
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) { }
            @Override public void onDone(String id) { js("KavOffline._spoken()"); }
            @Override public void onError(String id) { js("KavOffline._spoken()"); }
        });
        show();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (handlePairIntent(intent)) { loaded = false; show(); }
    }

    /** kav://pair?u=https://pc.tailnet.ts.net&t=TOKEN (the "Open in the Kav app" button in the browser) */
    private boolean handlePairIntent(Intent intent) {
        Uri d = intent == null ? null : intent.getData();
        if (d == null || !"kav".equals(d.getScheme())) return false;
        return savePair(d.getQueryParameter("u"), d.getQueryParameter("t"));
    }

    private boolean savePair(String url, String token) {
        if (url == null || token == null || !url.startsWith("http") || !token.matches("[A-Za-z0-9_\\-]{8,}")) return false;
        Uri u = Uri.parse(url);
        String origin = u.getScheme() + "://" + u.getHost() + (u.getPort() > 0 ? ":" + u.getPort() : "");
        KavService.Prefs.of(this).edit().putString("url", origin).putString("token", token).apply();
        return true;
    }

    private void show() {
        SharedPreferences p = KavService.Prefs.of(this);
        String url = p.getString("url", ""), token = p.getString("token", "");
        if (url.isEmpty() || token.isEmpty()) { showPairing(); return; }
        if (web == null) {
            web = makeWebView();
        }
        setContentView(web);
        if (!loaded) {
            web.loadUrl(url + "/#token=" + token);
            loaded = true;
        }
    }

    private void showPairing() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(56, 56, 56, 56);
        box.setBackgroundColor(Color.parseColor("#05070d"));
        TextView title = new TextView(this);
        title.setText("KAV");
        title.setTextSize(28);
        title.setTextColor(Color.parseColor("#23d5ff"));
        title.setGravity(Gravity.CENTER);
        TextView how = new TextView(this);
        how.setText(t("Pair with your PC:\n\n1. On the PC: Kav tray icon → Connect phone…\n2. Scan the QR code with this phone; "
                        + "it opens Kav in the browser.\n3. There: ☰ → “Open in the Kav app”.\n\nOr paste the link from the "
                        + "QR code here:",
                "Bilgisayarınla eşle:\n\n1. Bilgisayarda: Kav simgesi → Connect phone…\n2. QR kodu bu telefonla tara; "
                        + "Kav tarayıcıda açılır.\n3. Orada: ☰ → “Open in the Kav app”.\n\nYa da QR kodundaki bağlantıyı "
                        + "buraya yapıştır:"));
        how.setTextColor(Color.parseColor("#e6edf7"));
        how.setTextSize(16);
        how.setPadding(0, 40, 0, 24);
        EditText link = new EditText(this);
        link.setHint("https://….ts.net/#token=…");
        link.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        link.setTextColor(Color.WHITE);
        link.setHintTextColor(Color.parseColor("#8794ad"));
        Button ok = new Button(this);
        ok.setText(t("Pair", "Eşle"));
        ok.setOnClickListener(v -> {
            String s = link.getText().toString().trim();
            int i = s.indexOf("#token=");
            if (i < 0 || !savePair(s.substring(0, i), s.substring(i + 7))) {
                Toast.makeText(this, t("That isn't a Kav link", "Bu bir Kav bağlantısı değil"), Toast.LENGTH_LONG).show();
                return;
            }
            loaded = false;
            show();
            startKav(true);
        });
        box.addView(title);
        box.addView(how);
        box.addView(link, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        box.addView(ok);
        setContentView(box);
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private WebView makeWebView() {
        WebView w = new WebView(this);
        w.setBackgroundColor(Color.parseColor("#05070d"));
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setGeolocationEnabled(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setUserAgentString(s.getUserAgentString() + " KavApp/1");
        w.addJavascriptInterface(new Bridge(), "KavNative");
        w.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                String home = KavService.Prefs.of(MainActivity.this).getString("url", "");
                if (u.toString().startsWith(home)) return false;     // the Kav page itself
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (Exception ignored) { }
                return true;                                           // other links open outside
            }
        });
        w.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(PermissionRequest req) {
                // only the paired Kav page gets the microphone / camera, and only what Android already allowed
                String home = KavService.Prefs.of(MainActivity.this).getString("url", "");
                if (!req.getOrigin().toString().startsWith(home)) { req.deny(); return; }
                List<String> ok = new ArrayList<>();
                for (String r : req.getResources()) {
                    if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r) && has(Manifest.permission.RECORD_AUDIO)) ok.add(r);
                    if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r) && has(Manifest.permission.CAMERA)) ok.add(r);
                }
                runOnUiThread(() -> { if (ok.isEmpty()) req.deny(); else req.grant(ok.toArray(new String[0])); });
            }

            @Override
            public boolean onShowFileChooser(WebView v, android.webkit.ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (fileCb != null) fileCb.onReceiveValue(null);
                fileCb = cb;
                try {
                    startActivityForResult(p.createIntent(), 7);
                } catch (Exception e) {
                    fileCb = null;
                    return false;
                }
                return true;
            }

            @Override
            public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback cb) {
                String home = KavService.Prefs.of(MainActivity.this).getString("url", "");
                cb.invoke(origin, origin.startsWith(home) && has(Manifest.permission.ACCESS_FINE_LOCATION), false);
            }
        });
        return w;
    }

    private boolean has(String perm) { return checkSelfPermission(perm) == PackageManager.PERMISSION_GRANTED; }

    private void askPermissions() {
        List<String> want = new ArrayList<>();
        for (String p : new String[]{Manifest.permission.RECORD_AUDIO, Manifest.permission.CAMERA,
                Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION}) {
            if (!has(p)) want.add(p);
        }
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) want.add(Manifest.permission.POST_NOTIFICATIONS);
        if (!want.isEmpty()) requestPermissions(want.toArray(new String[0]), 1);
    }

    @Override
    protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (code == 7 && fileCb != null) {
            fileCb.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
            fileCb = null;
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        startKav(true);                       // the service needs the microphone permission
    }

    private void startKav(boolean shown) {
        if (!has(Manifest.permission.RECORD_AUDIO)) return;
        Intent i = new Intent(this, KavService.class).setAction(shown ? KavService.ACT_UI_SHOWN : KavService.ACT_UI_HIDDEN);
        try {
            if (shown) startForegroundService(i); else startService(i);
        } catch (Exception ignored) { }
    }

    @Override
    protected void onStart() {
        super.onStart();
        startKav(true);                       // the call screen talks to the PC now; the service steps back
        if (web != null && !loaded) show();
    }

    @Override
    protected void onStop() {
        super.onStop();
        stopListening();
        if (tts != null) tts.stop();
        if (web != null) {                     // close the page's connection: the PC takes one phone at a time
            web.loadUrl("about:blank");
            loaded = false;
        }
        startKav(false);                      // the service listens for "Hey Kav" while the app is closed
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (tts != null) tts.shutdown();
        if (recognizer != null) recognizer.destroy();
        super.onDestroy();
    }

    private void js(String code) {
        runOnUiThread(() -> { if (web != null) web.evaluateJavascript("window.KavOffline && " + code, null); });
    }

    // ------------------------------------------------------------------ speech recognition for offline mode
    private void listen(String lang) {
        if (!SpeechRecognizer.isRecognitionAvailable(this)) { js("KavOffline._recEnd('unavailable')"); return; }
        stopListening();
        recognizer = SpeechRecognizer.createSpeechRecognizer(this);
        recognizer.setRecognitionListener(new RecognitionListener() {
            @Override public void onReadyForSpeech(Bundle b) { }
            @Override public void onBeginningOfSpeech() { }
            @Override public void onRmsChanged(float v) { }
            @Override public void onBufferReceived(byte[] b) { }
            @Override public void onEndOfSpeech() { }
            @Override public void onError(int error) { done(null, "error " + error); }
            @Override public void onResults(Bundle b) { done(first(b), null); }
            @Override public void onPartialResults(Bundle b) {
                String s = first(b);
                if (s != null) js("KavOffline._heard(" + JSONObject.quote(s) + ", false)");
            }
            @Override public void onEvent(int type, Bundle b) { }

            private void done(String text, String err) {
                if (text != null) js("KavOffline._heard(" + JSONObject.quote(text) + ", true)");
                js("KavOffline._recEnd(" + (err == null ? "null" : JSONObject.quote(err)) + ")");
            }
        });
        Intent i = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                .putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang)
                .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
        recognizer.startListening(i);
    }

    private static String first(Bundle b) {
        ArrayList<String> r = b == null ? null : b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        return r == null || r.isEmpty() ? null : r.get(0);
    }

    private void stopListening() {
        if (recognizer != null) { recognizer.destroy(); recognizer = null; }
    }

    /** window.KavNative in the page. */
    private final class Bridge {
        @JavascriptInterface public boolean isApp() { return true; }
        @JavascriptInterface public String version() { return "1"; }

        /** The page knows the current pairing token (also after pairing again on the PC). */
        @JavascriptInterface public void pair(String origin, String token) { savePair(origin, token); }

        @JavascriptInterface public void listen(String lang) { runOnUiThread(() -> MainActivity.this.listen(lang)); }
        @JavascriptInterface public void stopListen() { runOnUiThread(MainActivity.this::stopListening); }

        @JavascriptInterface public boolean speak(String text, String lang) {
            if (!ttsReady) return false;
            tts.setLanguage(Locale.forLanguageTag(lang));
            tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "kav");
            return true;
        }
        @JavascriptInterface public void stopSpeak() { if (tts != null) tts.stop(); }

        @JavascriptInterface public boolean background() { return KavService.Prefs.of(MainActivity.this).getBoolean("background", true); }
        @JavascriptInterface public void setBackground(boolean on) {
            KavService.Prefs.of(MainActivity.this).edit().putBoolean("background", on).apply();
        }

        /** Android may stop a background app to save battery: this opens the setting that lets Kav keep listening. */
        @SuppressLint("BatteryLife")
        @JavascriptInterface public void batterySettings() {
            PowerManager pm = getSystemService(PowerManager.class);
            Intent i = pm.isIgnoringBatteryOptimizations(getPackageName())
                    ? new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
                    : new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + getPackageName()));
            runOnUiThread(() -> { try { startActivity(i); } catch (Exception ignored) { } });
        }
        @JavascriptInterface public boolean batteryOk() {
            return getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(getPackageName());
        }
    }
}
