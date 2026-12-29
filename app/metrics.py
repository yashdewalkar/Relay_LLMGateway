"""Small Prometheus text-format exporter; bounded labels from configuration only."""
from collections import defaultdict

class Metrics:
    def __init__(self):
        self.requests=defaultdict(int)
        self.attempts=defaultdict(int)
        self.fallbacks=defaultdict(int)
        self.tokens=defaultdict(int)
        self.cost=defaultdict(int)
        self.latency_count=defaultdict(int)
        self.latency_sum=defaultdict(float)
        self.latency_buckets=defaultdict(int)
        self.bounds=(0.05,0.1,0.25,0.5,1,2,5,10,30,120)

    def observe(self,target,seconds):
        self.latency_count[target]+=1
        self.latency_sum[target]+=seconds
        for bound in self.bounds:
            if seconds<=bound: self.latency_buckets[target,bound]+=1

    def render(self):
        lines=[]
        def metric(name,kind,values,labels):
            lines.append(f"# TYPE {name} {kind}")
            for key,value in sorted(values.items()):
                if not isinstance(key,tuple): key=(key,)
                tag=",".join(f'{label}="{v}"' for label,v in zip(labels,key))
                lines.append(f"{name}{{{tag}}} {value}")
        metric("relay_requests_total","counter",self.requests,("route","outcome"))
        metric("relay_provider_attempts_total","counter",self.attempts,("target","outcome"))
        metric("relay_fallbacks_total","counter",self.fallbacks,("route",))
        metric("relay_tokens_total","counter",self.tokens,("target","direction"))
        metric("relay_estimated_cost_microusd_total","counter",self.cost,("target",))
        name="relay_provider_latency_seconds"
        lines.append(f"# TYPE {name} histogram")
        for target in sorted(self.latency_count):
            for bound in self.bounds:
                lines.append(f'{name}_bucket{{target="{target}",le="{bound}"}} {self.latency_buckets[target,bound]}')
            lines.append(f'{name}_bucket{{target="{target}",le="+Inf"}} {self.latency_count[target]}')
            lines.append(f'{name}_count{{target="{target}"}} {self.latency_count[target]}')
            lines.append(f'{name}_sum{{target="{target}"}} {self.latency_sum[target]}')
        return "\n".join(lines)+"\n"
