// CrossLayer testbench for PicoRV32 (Icarus Verilog).
//
// Loads a program into 64 KB of memory, releases reset, and prints one line
// per retired instruction from the core's RISC-V Formal Interface (RVFI).
// Stores to OUT_ADDR are program output. The run ends on a trap (EBREAK,
// illegal instruction) or after +max_cycles.
//
// Plusargs:
//   +hex=FILE          program image for $readmemh (default program.hex)
//   +words=N           number of words in the image (default: fill memory)
//   +max_cycles=N      cycle limit (default 100000)
//   +wait_states=N     extra cycles before memory answers (default 0)
//   +lookahead         memory on the core's look-ahead port: it answers in the
//                      first cycle of a request, the memory that PicoRV32's
//                      documented cycles per instruction assume
//   +vcd=FILE          write a waveform of the testbench and core top level
//   +commit_log        print Spike-style commit lines instead of RET lines
//   +no_retire_lines   print no retirement lines (the waveform is the trace)
//
// Output lines (parsed by crosslayer/integrations/rv32i/adapter.py):
//   BOOT    max_cycles=.. wait_states=.. bus_checks=.. lookahead=..
//   RET     cyc=.. ord=.. pc=.. insn=.. rs1=.. rs1v=.. rs2=.. rs2v=.. rd=.. rdv=..
//           npc=.. maddr=.. wmask=.. wdata=.. trap=..
//   or, with +commit_log, the Spike --log-commits format:
//   core   0: 3 0xPC (0xINSN) [xRD 0xVALUE] [mem 0xBYTE_ADDR [0xSTORE_DATA]]
//   core   0: exception trap_breakpoint, epc 0xPC
//   OUT     cyc=.. data=..
//   BUSERR  cyc=.. addr=..
//   HALT    cyc=.. retired=..
//   TIMEOUT cyc=.. retired=..
//   PROTO   cyc=.. rule=..     bus protocol violation: 1 mem_valid unknown, 2 a
//           request changed or was withdrawn before mem_ready answered it,
//           3 mem_valid still high after the answer, 4 unaligned address
// The bus is watched for a few cycles after the halting trap too (HALT is
// printed at the trap), because a core can still misbehave there.

`timescale 1 ns / 1 ps

module tb;
	localparam MEM_WORDS = 16384;
	localparam [31:0] OUT_ADDR = 32'h1000_0000;

	reg clk = 0;
	reg resetn = 0;
	always #5 clk = ~clk;  // 10 ns clock period

	reg [31:0] memory [0:MEM_WORDS-1];
	reg [1023:0] hex_file;
	reg [1023:0] vcd_file;
	integer max_cycles, wait_states, wait_count, cycle, retired, words, i, shift;
	reg halting, commit_log, retire_lines, lookahead;
	reg [3:0] lanes;
	reg [31:0] data;

	wire        mem_valid, mem_instr;
	reg         mem_ready;
	wire [31:0] mem_addr, mem_wdata;
	wire [ 3:0] mem_wstrb;
	reg  [31:0] mem_rdata;
	wire        mem_la_read, mem_la_write;
	wire [31:0] mem_la_addr, mem_la_wdata;
	wire [ 3:0] mem_la_wstrb;
	wire        trap;

	wire        rvfi_valid, rvfi_trap;
	wire [63:0] rvfi_order;
	wire [31:0] rvfi_insn, rvfi_pc_rdata, rvfi_pc_wdata;
	wire [ 4:0] rvfi_rs1_addr, rvfi_rs2_addr, rvfi_rd_addr;
	wire [31:0] rvfi_rs1_rdata, rvfi_rs2_rdata, rvfi_rd_wdata;
	wire [31:0] rvfi_mem_addr, rvfi_mem_rdata, rvfi_mem_wdata;
	wire [ 3:0] rvfi_mem_rmask, rvfi_mem_wmask;

	picorv32 #(
		.REGS_INIT_ZERO(1),
		.CATCH_MISALIGN(1),
		.CATCH_ILLINSN(1)
	) uut (
		.clk(clk), .resetn(resetn), .trap(trap),
		.mem_valid(mem_valid), .mem_instr(mem_instr), .mem_ready(mem_ready),
		.mem_addr(mem_addr), .mem_wdata(mem_wdata), .mem_wstrb(mem_wstrb), .mem_rdata(mem_rdata),
		.mem_la_read(mem_la_read), .mem_la_write(mem_la_write), .mem_la_addr(mem_la_addr),
		.mem_la_wdata(mem_la_wdata), .mem_la_wstrb(mem_la_wstrb),
		.pcpi_wr(1'b0), .pcpi_rd(32'b0), .pcpi_wait(1'b0), .pcpi_ready(1'b0),
		.irq(32'b0),
		.rvfi_valid(rvfi_valid), .rvfi_order(rvfi_order), .rvfi_insn(rvfi_insn),
		.rvfi_trap(rvfi_trap),
		.rvfi_rs1_addr(rvfi_rs1_addr), .rvfi_rs2_addr(rvfi_rs2_addr),
		.rvfi_rs1_rdata(rvfi_rs1_rdata), .rvfi_rs2_rdata(rvfi_rs2_rdata),
		.rvfi_rd_addr(rvfi_rd_addr), .rvfi_rd_wdata(rvfi_rd_wdata),
		.rvfi_pc_rdata(rvfi_pc_rdata), .rvfi_pc_wdata(rvfi_pc_wdata),
		.rvfi_mem_addr(rvfi_mem_addr), .rvfi_mem_rmask(rvfi_mem_rmask), .rvfi_mem_wmask(rvfi_mem_wmask),
		.rvfi_mem_rdata(rvfi_mem_rdata), .rvfi_mem_wdata(rvfi_mem_wdata)
	);

	initial begin
		for (i = 0; i < MEM_WORDS; i = i + 1) memory[i] = 0;
		if (!$value$plusargs("hex=%s", hex_file)) hex_file = "program.hex";
		if (!$value$plusargs("max_cycles=%d", max_cycles)) max_cycles = 100000;
		if (!$value$plusargs("wait_states=%d", wait_states)) wait_states = 0;
		if (!$value$plusargs("words=%d", words)) words = MEM_WORDS;
		lookahead = $test$plusargs("lookahead");
		commit_log = $test$plusargs("commit_log");
		retire_lines = !$test$plusargs("no_retire_lines");
		if ($value$plusargs("vcd=%s", vcd_file)) begin
			$dumpfile(vcd_file);
			$dumpvars(1, tb);
			$dumpvars(1, tb.uut);
		end
		$readmemh(hex_file, memory, 0, words - 1);
		$display("BOOT max_cycles=%0d wait_states=%0d bus_checks=1 lookahead=%0d", max_cycles, wait_states, lookahead);
		cycle = 0;
		retired = 0;
		wait_count = 0;
		halting = 0;
		repeat (10) @(posedge clk);
		resetn <= 1;
	end

	// One transfer; OUT_ADDR is an output port.
	task access(input [31:0] addr, input [31:0] wdata, input [3:0] wstrb);
		begin
			mem_rdata <= 0;
			if (addr == OUT_ADDR) begin
				if (wstrb) $display("OUT cyc=%0d data=%08x", cycle, wdata);
			end else if (addr < 4 * MEM_WORDS) begin
				mem_rdata <= memory[addr >> 2];
				if (wstrb[0]) memory[addr >> 2][ 7: 0] <= wdata[ 7: 0];
				if (wstrb[1]) memory[addr >> 2][15: 8] <= wdata[15: 8];
				if (wstrb[2]) memory[addr >> 2][23:16] <= wdata[23:16];
				if (wstrb[3]) memory[addr >> 2][31:24] <= wdata[31:24];
			end else begin
				$display("BUSERR cyc=%0d addr=%08x", cycle, addr);
			end
		end
	endtask

	// Memory: answers after wait_states extra cycles, or at once on the look-ahead
	// port. Read data is there only in the cycle that answers: the core has to
	// latch it (LATCHED_MEM_RDATA is 0).
	always @(posedge clk) begin
		mem_ready <= 0;
		mem_rdata <= 32'bx;
		if (lookahead) begin
			mem_ready <= mem_la_read || mem_la_write;
			if (mem_la_read || mem_la_write) access(mem_la_addr, mem_la_wdata, mem_la_write ? mem_la_wstrb : 4'b0);
		end else if (resetn && mem_valid && !mem_ready) begin
			if (wait_count < wait_states) begin
				wait_count <= wait_count + 1;
			end else begin
				wait_count <= 0;
				mem_ready <= 1;
				access(mem_addr, mem_wdata, mem_wstrb);
			end
		end
	end

	// Bus protocol of PicoRV32's native memory interface.
	integer drain = 0;
	reg was_valid = 0, was_ready = 0;
	reg [31:0] was_addr, was_wdata;
	reg [3:0] was_wstrb;
	always @(posedge clk) begin
		if (resetn) begin
			if (mem_valid === 1'bx) $display("PROTO cyc=%0d rule=1", cycle);
			else if (was_valid && !was_ready && (!mem_valid || mem_addr !== was_addr || mem_wstrb !== was_wstrb
			                                     || (|was_wstrb && mem_wdata !== was_wdata)))
				$display("PROTO cyc=%0d rule=2", cycle);
			else if (was_valid && was_ready && mem_valid) $display("PROTO cyc=%0d rule=3", cycle);
			else if (mem_valid && mem_addr[1:0] !== 2'b00) $display("PROTO cyc=%0d rule=4", cycle);
		end
		was_valid <= resetn && mem_valid;
		was_ready <= mem_ready;
		was_addr <= mem_addr;
		was_wdata <= mem_wdata;
		was_wstrb <= mem_wstrb;
	end

	// One Spike-style commit line from the RVFI signals. Memory accesses are
	// printed at their byte address, and store data at its access width.
	task print_commit;
		begin
			if (rvfi_trap) begin
				if (rvfi_insn == 32'h0010_0073)
					$display("core   0: exception trap_breakpoint, epc 0x%08x", rvfi_pc_rdata);
				else if (rvfi_insn == 32'h0000_0073)
					$display("core   0: exception trap_machine_ecall, epc 0x%08x", rvfi_pc_rdata);
				else
					$display("core   0: exception trap_illegal_instruction, epc 0x%08x", rvfi_pc_rdata);
			end else begin
				lanes = rvfi_mem_wmask ? rvfi_mem_wmask : rvfi_mem_rmask;
				shift = lanes[0] ? 0 : lanes[1] ? 1 : lanes[2] ? 2 : 3;
				data = rvfi_mem_wdata >> (8 * shift);
				$write("core   0: 3 0x%08x (0x%08x)", rvfi_pc_rdata, rvfi_insn);
				if (rvfi_rd_addr != 0) $write(" x%0d 0x%08x", rvfi_rd_addr, rvfi_rd_wdata);
				if (lanes != 0) $write(" mem 0x%08x", rvfi_mem_addr + shift);
				case (rvfi_mem_wmask)
					4'b0000: ;
					4'b1111: $write(" 0x%h", data);
					4'b0011, 4'b1100: $write(" 0x%h", data[15:0]);
					default: $write(" 0x%h", data[7:0]);
				endcase
				$write("\n");
			end
		end
	endtask

	// Trace: one line per retired instruction, then stop on a trap or the cycle limit.
	always @(posedge clk) begin
		if (resetn) begin
			cycle <= cycle + 1;
			if (rvfi_valid && !halting) begin
				retired = retired + 1;
				if (!retire_lines) ;
				else if (commit_log) print_commit;
				else $display("RET cyc=%0d ord=%0d pc=%08x insn=%08x rs1=%0d rs1v=%08x rs2=%0d rs2v=%08x rd=%0d rdv=%08x npc=%08x maddr=%08x wmask=%x wdata=%08x trap=%0d",
					cycle, rvfi_order, rvfi_pc_rdata, rvfi_insn,
					rvfi_rs1_addr, rvfi_rs1_rdata, rvfi_rs2_addr, rvfi_rs2_rdata,
					rvfi_rd_addr, rvfi_rd_wdata, rvfi_pc_wdata,
					rvfi_mem_addr, rvfi_mem_wmask, rvfi_mem_wdata, rvfi_trap);
				if (rvfi_trap) begin
					halting = 1;
					$display("HALT cyc=%0d retired=%0d", cycle, retired);
					drain = 12 + 2 * wait_states;
				end
			end
			if (drain > 0) begin
				drain = drain - 1;
				if (drain == 0) $finish(0);
			end
			if (!halting && cycle >= max_cycles) begin
				halting = 1;
				$display("TIMEOUT cyc=%0d retired=%0d", cycle, retired);
				$finish(0);
			end
		end
	end
endmodule
