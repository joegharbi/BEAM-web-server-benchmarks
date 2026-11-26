package bench;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Spring Boot reference server: the same small page as the other servers of experiments/erlang-variants, served by a
 * plain Spring Web controller on Spring Boot's default embedded Tomcat. Nothing is tuned: Spring Boot as it comes.
 * Server contract (framework README): listen on PORT, 8001 when it is unset (application.properties).
 */
@SpringBootApplication
@RestController
public class Application {

    private static final String PAGE =
            "<!DOCTYPE html><html><head><title>Energy Test</title></head><body><h1>Hello, Energy Test!</h1></body></html>";

    @GetMapping(value = "/", produces = "text/html;charset=utf-8")
    public String index() {
        return PAGE;
    }

    public static void main(String[] args) {
        SpringApplication.run(Application.class, args);
    }
}
