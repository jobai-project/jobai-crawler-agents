import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.dataformat.yaml.YAMLFactory;
import com.jobai.backend.domain.crawler.service.DeclarativeCrawler;
import com.jobai.backend.domain.crawler.service.JobRecord;
import com.jobai.backend.domain.crawler.spec.CrawlSpec;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.client.ClientHttpResponse;
import org.springframework.web.client.RestClient;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/**
 * 운영 엔진(DeclarativeCrawler)을 녹화 응답으로 돌린다. 백엔드 소스는 읽어서 컴파일만 하고 고치지 않는다.
 * 인터셉터가 execution.execute() 를 부르지 않으므로 네트워크로 나가지 않는다.
 * 입력: jobs.json = [{id, spec(YAML 경로), recording(폴더)}], 출력: 결과 JSON 경로
 */
public class JavaReplay {
    static final ObjectMapper JSON = new ObjectMapper();

    /** 인코딩 차이를 없앤 비교용 주소. 쿼리 순서와 중복은 그대로 둔다. */
    static String key(URI u) {
        StringBuilder sb = new StringBuilder(u.getScheme() + "://" + u.getRawAuthority() + dec(u.getRawPath().isEmpty() ? "/" : u.getRawPath().replace("+", "%2B")));
        if (u.getRawQuery() != null && !u.getRawQuery().isEmpty()) {
            for (String p : u.getRawQuery().split("&")) {
                String[] kv = p.split("=", 2);
                sb.append('\n').append(dec(kv[0])).append('=').append(kv.length > 1 ? dec(kv[1]) : "");
            }
        }
        return sb.toString();
    }

    static String dec(String s) { return URLDecoder.decode(s, StandardCharsets.UTF_8); }

    record Reply(HttpStatusCode status, HttpHeaders headers, byte[] body) implements ClientHttpResponse {
        public HttpStatusCode getStatusCode() { return status; }
        public String getStatusText() { return ""; }
        public HttpHeaders getHeaders() { return headers; }
        public InputStream getBody() { return new ByteArrayInputStream(body); }
        public void close() { }
    }

    static Map<String, Object> run(JsonNode job, boolean detail) {
        Map<String, Object> out = new LinkedHashMap<>();
        List<String> misses = new ArrayList<>(), redirected = new ArrayList<>();
        out.put("misses", misses);
        out.put("redirected", redirected);
        try {
            Path rec = Path.of(job.get("recording").asText());
            Map<String, JsonNode> index = new HashMap<>();
            for (String line : Files.readAllLines(rec.resolve("index.jsonl"))) {
                JsonNode e = JSON.readTree(line);
                if ("collect".equals(e.get("role").asText()) && "GET".equals(e.get("method").asText()))
                    index.put(key(URI.create(e.get("url").asText())), e);
            }
            RestClient.Builder b = RestClient.builder().requestInterceptor((req, body, exec) -> {
                JsonNode e = index.get(key(req.getURI()));
                if (e == null) {
                    misses.add(req.getURI().toString());
                    throw new java.io.IOException("REPLAY_MISS " + req.getURI());
                }
                if (e.hasNonNull("error")) throw new java.io.IOException(e.get("error").get("message").asText());
                if (e.path("redirected").asBoolean()) redirected.add(req.getURI().toString());
                HttpHeaders h = new HttpHeaders();
                e.get("headers").fields().forEachRemaining(x -> h.add(x.getKey(), x.getValue().asText()));
                return new Reply(HttpStatus.valueOf(e.get("status").asInt()), h, Files.readAllBytes(rec.resolve(e.get("body_file").asText())));
            });
            CrawlSpec spec = new ObjectMapper(new YAMLFactory()).readValue(Path.of(job.get("spec").asText()).toFile(), CrawlSpec.class);
            if (!detail) spec.setDetail(null);
            List<Map<String, Object>> rows = new ArrayList<>();
            for (JobRecord r : new DeclarativeCrawler(b, new ObjectMapper()).collect(spec)) rows.add(r.asMap());
            out.put("records", rows);
        } catch (Exception e) {
            out.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        return out;
    }

    public static void main(String[] a) throws Exception {
        Map<String, Object> all = new LinkedHashMap<>();
        for (JsonNode job : JSON.readTree(Path.of(a[0]).toFile())) {
            Map<String, Object> two = new LinkedHashMap<>();
            two.put("list", run(job, false));
            two.put("detail", run(job, true));
            all.put(job.get("id").asText(), two);
        }
        JSON.writeValue(Path.of(a[1]).toFile(), all);
    }
}
