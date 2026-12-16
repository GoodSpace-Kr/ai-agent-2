package local.agent2;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.OffsetDateTime;
import java.util.*;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@SpringBootApplication
@RestController
public class FactorServer {
    public static void main(String[] args) { SpringApplication.run(FactorServer.class,args); }
    private static final Set<String> SEMANTIC = Set.of(
        "F44","F45","F57","F58","F59","F60","F61","F64","F65","F70",
        "F71","F72","F73","F74","F75","F76","F77","F78","F79");
    private final JdbcTemplate db;
    private final ObjectMapper mapper;
    public FactorServer(JdbcTemplate db,ObjectMapper mapper){ this.db=db; this.mapper=mapper; }

    @GetMapping("/health") public Map<String,Integer> health(){
        return Map.of("batches",db.queryForObject("SELECT count(*) FROM factor_api.batches",Integer.class));
    }
    private static void check(boolean valid){
        if (!valid) throw new ResponseStatusException(HttpStatus.UNPROCESSABLE_ENTITY);
    }
    @PostMapping("/v1/batches")
    @Transactional
    public Map<String,Object> store(@RequestBody JsonNode b) throws Exception {
        String id=b.path("batchId").asText("");
        check(id.matches("[a-f0-9]{64}") && b.path("events").isArray() &&
            b.path("synthetic").isBoolean() && !b.path("synthetic").asBoolean() &&
            b.path("persisted").asBoolean(false) && b.path("version").asText().equals("extract-v1"));
        var old=db.queryForList("SELECT body FROM factor_api.batches WHERE batch_id=?",String.class,id);
        if(!old.isEmpty()){
            if(!mapper.readTree(old.getFirst()).equals(b)) throw new ResponseStatusException(HttpStatus.CONFLICT);
            return Map.of("batchId",id,"duplicate",true);
        }
        OffsetDateTime time;
        try { time=OffsetDateTime.parse(b.path("availableAt").asText()); }
        catch(Exception e){ throw new ResponseStatusException(HttpStatus.UNPROCESSABLE_ENTITY); }
        db.update("INSERT INTO factor_api.batches VALUES (?,?)",id,b.toString());
        int count=0;
        for(var event:b.path("events")){
            String eid=event.path("eventId").asText("");
            check(eid.startsWith("news:"+id+":") && eid.length()<=160 && event.path("mappings").isArray());
            for(var m:event.path("mappings")){
                String ticker=m.path("ticker").asText(), factor=m.path("factor_id").asText();
                String state=m.path("status").asText();
                var v=m.path("value");
                check(Set.of("NVDA","META","MSFT","TSLA").contains(ticker) &&
                    factor.matches("F(0[1-9]|[1-7][0-9]|80)") &&
                    m.path("evidence_ids").isArray() && m.path("evidence_ids").size()>0 &&
                    (state.equals("CALCULATED") && !SEMANTIC.contains(factor) &&
                        v.isNumber() && Double.isFinite(v.asDouble()) ||
                     state.equals("SCORED") && SEMANTIC.contains(factor) &&
                        m.path("unit").asText().equals("score") && v.isNumber() &&
                        Math.abs(v.asDouble()) <= 1 && !m.path("reason").asText("").isBlank() ||
                     state.equals("REVIEW") && v.isNull()));
                db.update("INSERT INTO factor_api.observations VALUES (?,?,?,?,?,?,?,?)",
                    id,eid,ticker,factor,time,v.isNull()?null:v.asDouble(),state,m.path("evidence_ids").toString());
                count++;
            }
        }
        return Map.of("batchId",id,"rows",count);
    }
    @GetMapping("/v1/factors/{ticker}")
    public List<Map<String,Object>> factors(@PathVariable String ticker){
        return db.queryForList("SELECT * FROM factor_api.observations WHERE ticker=? ORDER BY available_at DESC LIMIT 500",ticker);
    }
}
