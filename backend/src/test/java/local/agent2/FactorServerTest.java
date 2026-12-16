package local.agent2;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.web.server.ResponseStatusException;
import static org.junit.jupiter.api.Assertions.*;

@org.springframework.test.context.TestExecutionListeners(org.springframework.test.context.support.DependencyInjectionTestExecutionListener.class)
@SpringBootTest(properties={"spring.datasource.url=jdbc:h2:mem:agent2;MODE=PostgreSQL","spring.datasource.password="})
class FactorServerTest {
 @Autowired FactorServer server;
 @Autowired ObjectMapper mapper;
 @Test void contractRoundTrip() throws Exception {
    var b=(ObjectNode)mapper.readTree(getClass().getResourceAsStream("/preview.json"));
    assertThrows(ResponseStatusException.class,()->server.store(b));
    b.put("source","stub").put("synthetic",false).put("persisted",true);
    var score=(ObjectNode)b.at("/events/1/mappings/0");
    assertEquals("F76",score.path("factor_id").asText());
    score.put("unit","score").put("status","SCORED").put("value",-1.01);
    assertThrows(ResponseStatusException.class,()->server.store(b));
    score.put("value",0.63).put("factor_id","F80");
    assertThrows(ResponseStatusException.class,()->server.store(b));
    score.put("factor_id","F76");
    assertEquals(2,server.store(b).get("rows"));
    var saved=server.factors("NVDA").stream()
        .filter(m->"F76".equals(m.get("factor_id"))).findFirst().orElseThrow();
    assertEquals("SCORED",saved.get("state"));
    assertEquals(0.63,((Number)saved.get("factor_value")).doubleValue(),1e-9);
    assertEquals(true,server.store(b).get("duplicate"));
    assertEquals(2,server.factors("NVDA").size());
    b.put("source","different");
    assertThrows(ResponseStatusException.class,()->server.store(b));
 }
}
