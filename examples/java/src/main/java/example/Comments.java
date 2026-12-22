package example;

import org.jsoup.Jsoup;
import org.jsoup.safety.Whitelist;

public final class Comments {
    public static String clean(String html) {
        return Jsoup.clean(html, Whitelist.basic());
    }
}
