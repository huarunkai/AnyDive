package app.anydive.phone;

import okhttp3.OkHttpClient;
import okhttp3.Request;

import okio.ByteString;

import java.net.URI;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;

import javax.net.ssl.SSLContext;
import javax.net.ssl.X509TrustManager;

/** The fragment is local configuration. Never include it in a request URL. */
final class Pairing {
    final Request request;
    private final ByteString pin;

    Pairing(String input) {
        String[] parts = input.trim().split("#", -1);
        if (parts.length != 2) throw new IllegalArgumentException();
        URI uri = URI.create(parts[0]);
        if (!"wss".equals(uri.getScheme())
                || uri.getHost() == null
                || uri.getRawUserInfo() != null
                || uri.getQuery() != null
                || !"/phone".equals(uri.getRawPath())
                || !parts[1].matches("[a-zA-Z0-9_-]{32}" + "\\.[a-f0-9]{64}")) {
            throw new IllegalArgumentException();
        }
        Request.Builder builder =
                new Request.Builder()
                        .url(parts[0])
                        .header("Authorization", "Bearer " + parts[1].substring(0, 32));
        request = builder.build();
        pin = ByteString.decodeHex(parts[1].substring(33));
    }

    OkHttpClient client() throws Exception {
        OkHttpClient.Builder builder =
                new OkHttpClient.Builder()
                        .followRedirects(false)
                        .followSslRedirects(false)
                        .retryOnConnectionFailure(false)
                        .pingInterval(8, java.util.concurrent.TimeUnit.SECONDS);
        X509TrustManager trust =
                new X509TrustManager() {
                    public X509Certificate[] getAcceptedIssuers() {
                        return new X509Certificate[0];
                    }
                    public void checkClientTrusted(X509Certificate[] chain, String auth)
                            throws CertificateException {
                        throw new CertificateException();
                    }
                    public void checkServerTrusted(X509Certificate[] chain, String auth)
                            throws CertificateException {
                        if (chain == null || chain.length == 0)
                            throw new CertificateException();
                        chain[0].checkValidity();
                        ByteString hash = ByteString.of(chain[0].getEncoded()).sha256();
                        if (!MessageDigest.isEqual(pin.toByteArray(), hash.toByteArray())) {
                            throw new CertificateException("Pairing mismatch");
                        }
                    }
                };
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(null, new X509TrustManager[] {trust}, null);
        // OkHttp's normal hostname check still applies.
        builder.sslSocketFactory(context.getSocketFactory(), trust);
        return builder.build();
    }
}
