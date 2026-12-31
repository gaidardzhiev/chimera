#define CHIMERA_CORE_ONLY
#define RAM_SIZE 4096u
#define RO_SIZE 0u
#include "../chimera.cu"

#ifdef CHIMERA_CPU
void reference_step(ns_t *ns,uint8_t *ram) {
	run_slice(ns,nullptr,ram,1);
}
#else
void reference_step(ns_t *ns,uint8_t *ram);

#include <vector>
#include <type_traits>

#define CHECK(x) do { cudaError_t rc=(x); if (rc!=cudaSuccess) { \
	fprintf(stderr,"line %d %s\n",__LINE__,cudaGetErrorString(rc)); return 2; } } while (0)

static_assert(std::is_trivially_copyable<ns_t>::value,"nontrivial CUDA state");

static uint32_t encoding(unsigned i) { return (i/3)*4+i%3; }

static void setup(ns_t &ns,uint8_t *ram,uint32_t code,unsigned test) {
	memset(&ns,0,sizeof(ns));
	auto &c=ns.cpu;
	uint32_t pc=test==6?RAM_SIZE-2:512+(test&1)*2;
	c.pc=RAM_BASE+pc;
	c.priv=3;
	c.mtime=0x123456789ULL;
	c.mtimecmp=~0ULL;
	c.mtvec=test==7?RAM_BASE+0x100:0;
	ns.in_head=1;
	ns.in[0]=0xa7;
	ns.uart_lcr=3;
	for (unsigned j=1;j<32;j++) {
		uint32_t v=(j*0x9e3779b9u)^(code*0x3c6ef372u);
		switch(test) {
		case 0: v=0; break;
		case 1: v=RAM_BASE+2048+j*16; break;
		case 2: v=RAM_BASE+2049+j*16; break;
		case 3: v=UART_BASE; break;
		case 4: v=CLINT_BASE+CLINT_MTIME; break;
		case 5: break;
		case 6: v=RAM_BASE+RAM_SIZE-2; break;
		case 7: v=(j&1)?0x80000000u:0xffffffffu; break;
		}
		c.x[j]=v;
	}
	for (unsigned i=0;i<RAM_SIZE;i++) ram[i]=(uint8_t)((i*73u+code*37u)^(i>>4));
	ram[pc]=(uint8_t)code;
	ram[pc+1]=(uint8_t)(code>>8);
}

static bool illegal(const cpu_t &c) {
	return (c.status==ST_NO_HANDLER&&c.fault_cause==CAUSE_ILLEGAL)||
		   (c.mtvec&&c.mcause==CAUSE_ILLEGAL);
}

int main() {
	constexpr unsigned count=3u<<14;
	constexpr unsigned batch=1024;
	ns_t *dev;
	uint8_t *ram;
	CHECK(cudaMalloc(&dev,batch*sizeof(ns_t)));
	CHECK(cudaMalloc(&ram,batch*RAM_SIZE));
	std::vector<ns_t> ns(batch);
	std::vector<uint8_t> mem(batch*RAM_SIZE);
	std::vector<uint8_t> gold(RAM_SIZE);
	unsigned mismatches=0,legality=0;
	const char *labels[]={"zero","aligned","unaligned","uart","timer","mixed","last-halfword","trap-vector"};
	for (unsigned test=0;test<sizeof(labels)/sizeof(labels[0]);test++) {
		unsigned cpu_illegal=0,gpu_illegal=0,bad=0;
		for (unsigned first=0;first<count;first+=batch) {
			for (unsigned i=0;i<batch;i++)
				setup(ns[i],mem.data()+i*RAM_SIZE,encoding(first+i),test);
			CHECK(cudaMemcpy(dev,ns.data(),batch*sizeof(ns_t),cudaMemcpyHostToDevice));
			CHECK(cudaMemcpy(ram,mem.data(),batch*RAM_SIZE,cudaMemcpyHostToDevice));
			chimera_step<<<(batch+step_threads-1)/step_threads,step_threads>>>(dev,nullptr,ram,batch,1);
			CHECK(cudaGetLastError());
			CHECK(cudaMemcpy(ns.data(),dev,batch*sizeof(ns_t),cudaMemcpyDeviceToHost));
			CHECK(cudaMemcpy(mem.data(),ram,batch*RAM_SIZE,cudaMemcpyDeviceToHost));
			for (unsigned i=0;i<batch;i++) {
				ns_t want;
				uint32_t code=encoding(first+i);
				setup(want,gold.data(),code,test);
				reference_step(&want,gold.data());
				const auto &r=want.cpu;
				const auto &s=ns[i].cpu;
				bool a=illegal(r),b=illegal(s);
				cpu_illegal+=a;
				gpu_illegal+=b;
				legality+=a!=b;
				bool changed=memcmp(&want,&ns[i],sizeof(ns_t))!=0;
				bool writes=memcmp(gold.data(),mem.data()+i*RAM_SIZE,RAM_SIZE)!=0;
				if (changed||writes||a!=b||s.steps!=1) {
					if (bad<4) fprintf(stderr,"%s code=0x%04x pc=%08x/%08x illegal=%d/%d state_diff=%d ram_diff=%d\n",
						labels[test],code,r.pc,s.pc,a,b,changed,writes);
					++bad;
				}
			}
		}
		mismatches+=bad;
		printf("%s checked=%u CPU_illegal=%u GPU_illegal=%u mismatches=%u\n",
			   labels[test],count,cpu_illegal,gpu_illegal,bad);
		fflush(stdout);
	}
	CHECK(cudaFree(ram));
	CHECK(cudaFree(dev));
	printf("encodings=%u states=8 checks=%u mismatches=%u legality_mismatches=%u\n",
		   count,count*8,mismatches,legality);
	return mismatches?1:0;
}
#endif
