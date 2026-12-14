// Reconstructed single-bearer PTM peripheral. One outstanding MAC frame
// per direction. Byte strobes are independent of the DSP symbol clock.
module ptm_device(
    input logic clk, reset,
    input logic cfg_we, cfg_y,
    input logic [23:0] cfg_addr, cfg_data,
    output logic enabled,
    output logic [10:0] tx_bits, rx_bits,
    output logic [23:0] tx_fec, rx_fec,
    input logic mac_we, mac_last, tx_step, rx_step,
    input logic [7:0] mac_in, line_in,
    input logic [10:0] mac_addr,
    output logic [7:0] line_out, mac_out,
    output logic [10:0] length,
    output logic valid_frame, locked, busy,
    output logic [31:0] rejects
);
    // Register addresses and packing follow the guest stores. The enable
    // predicate models the observed single-path profile, not a silicon spec.
    logic [23:0] mac_ctl, mac_clock, tx_ctl, rx_ctl, tx_path, rx_path;
    logic [23:0] tx_size, rx_size;
    logic rx_start;
    always_ff @(posedge clk) begin
        if (reset) begin
            mac_ctl <= 0; mac_clock <= 0; tx_ctl <= 0; rx_ctl <= 0;
            tx_path <= 0; rx_path <= 0; tx_size <= 0; rx_size <= 0;
            tx_fec <= 0; rx_fec <= 0; rx_start <= 0;
        end else if (cfg_we) begin
            if (!cfg_y) begin
                case (cfg_addr)
                    24'hffff94: mac_ctl <= cfg_data;
                    24'hffffa3: mac_clock <= cfg_data;
                    default: ;
                endcase
            end else begin
                case (cfg_addr)
                    24'hfffb01: tx_ctl <= cfg_data;
                    24'hfffc01: rx_ctl <= cfg_data;
                    24'hfffb04: tx_path <= cfg_data;
                    24'hfffc04: rx_path <= cfg_data;
                    24'hfffb06: tx_size <= cfg_data;
                    24'hfffc06: rx_size <= cfg_data;
                    24'hfffb08: tx_fec <= cfg_data;
                    24'hfffc08: rx_fec <= cfg_data;
                    24'hffffe7: rx_start <= cfg_data[3];
                    default: ;
                endcase
            end
        end
    end
    assign tx_bits = {tx_path[7:0],tx_size[18:16]};
    assign rx_bits = {rx_path[7:0],rx_size[18:16]};
    assign enabled = mac_ctl != 0 && mac_clock != 0 && tx_ctl != 0 && rx_ctl != 0 &&
                     tx_path[23] && rx_start && tx_bits != 0 && rx_bits != 0 &&
                     tx_fec[11:0] != 0 && rx_fec[11:0] != 0;

    function automatic logic [7:0] rev(input logic [7:0] x);
        for (int i=0; i<8; i++) rev[i] = x[7-i];
    endfunction
    function automatic logic [15:0] update(input logic [15:0] c, input logic [7:0] x);
        logic [15:0] v;
        v = c ^ {8'b0,x};
        for (int i=0; i<8; i++) v = (v>>1) ^ (v[0] ? 16'h8408 : 16'h0);
        return v;
    endfunction

    logic [7:0] tx_mem [0:2047], rx_mem [0:2047];
    logic [15:0] tx_crc, rx_crc;
    logic [10:0] loaded, cursor, remaining, count;
    logic [6:0] tpos, rpos;
    logic transmitting, ending, in_frame, control_word, finishing, saw_sync, missed;
    logic [5:0] tail_bytes;
    wire [7:0] field_in = rev(line_in);
    wire [6:0] end_code = 7'h10 + {1'b0,remaining[5:0]};
    wire [7:0] k = {1'b0,field_in[6:0]} - 8'h10;
    wire [7:0] tx_byte = cursor < loaded ? tx_mem[cursor] :
                         cursor == loaded ? ~tx_crc[7:0] : ~tx_crc[15:8];
    assign mac_out = rx_mem[mac_addr];
    assign busy = loaded != 0 || transmitting;
    always_ff @(posedge clk) begin
        if (reset || !enabled) begin
            loaded <= 0; cursor <= 0; remaining <= 0; tpos <= 0;
            transmitting <= 0; ending <= 0; tx_crc <= '1;
        end else if (mac_we) begin
            tx_mem[loaded] <= mac_in;
            loaded <= loaded + 1;
            tx_crc <= update(tx_crc,mac_in);
            if (mac_last) remaining <= loaded + 3;
        end else if (tx_step) begin
            tpos <= tpos == 64 ? 0 : tpos+1;
            if (tpos == 0) begin
                ending <= transmitting && remaining < 64;
                line_out <= rev(transmitting && remaining >= 64 ? 8'h0f : 8'hf0);
            end else if (tpos == 1 && ending) begin
                line_out <= rev({^end_code,end_code});
            end else if (tpos == 1 && !transmitting && remaining != 0) begin
                line_out <= rev(8'h50);
                transmitting <= 1;
            end else if (transmitting && remaining != 0) begin
                line_out <= rev(tx_byte);
                cursor <= cursor + 1;
                remaining <= remaining - 1;
            end else line_out <= 0;
            if (tpos == 64 && ending) begin
                loaded <= 0; cursor <= 0; tx_crc <= '1; transmitting <= 0;
            end
        end
    end

    // Aligned codeword input. Two valid syncs acquire lock. A second
    // consecutive bad sync removes it. A bad word aborts the current MAC frame.
    always_ff @(posedge clk) begin
        valid_frame <= 0;
        if (reset || !enabled) begin
            count <= 0; rpos <= 0; rx_crc <= '1; rejects <= 0;
            in_frame <= 0; finishing <= 0; control_word <= 0;
            locked <= 0; saw_sync <= 0; missed <= 0; tail_bytes <= 0;
        end else if (rx_step) begin
            rpos <= rpos == 64 ? 0 : rpos+1;
            if (rpos == 0) begin
                control_word <= field_in == 8'hf0;
                finishing <= 0;
                if (field_in == 8'hf0 || field_in == 8'h0f) begin
                    saw_sync <= 1; missed <= 0;
                    if (saw_sync) locked <= 1;
                end else begin
                    saw_sync <= 0; missed <= 1;
                    if (missed) locked <= 0;
                    if (in_frame) rejects <= rejects+1;
                    in_frame <= 0;
                end
            end else if (control_word && rpos == 1) begin
                if (!in_frame && field_in == 8'h50) begin
                    count <= 0; rx_crc <= '1; in_frame <= 1;
                end else if (in_frame && !(^field_in) && k < 64) begin
                    finishing <= 1; tail_bytes <= k[5:0];
                    if (k == 0) begin
                        in_frame <= 0;
                        if (locked && count >= 66 && rx_crc == 16'hf0b8) begin
                            length <= count-2; valid_frame <= 1;
                        end else rejects <= rejects+1;
                    end
                end else if (in_frame || field_in != 0) begin
                    in_frame <= 0; rejects <= rejects+1;
                end
            end else if (in_frame) begin
                if (count >= 1520) begin
                    in_frame <= 0; rejects <= rejects+1;
                end else begin
                    rx_mem[count] <= field_in;
                    count <= count+1;
                    rx_crc <= update(rx_crc,field_in);
                    if (finishing) begin
                        tail_bytes <= tail_bytes-1;
                        if (tail_bytes == 1) begin
                            in_frame <= 0;
                            if (locked && count >= 65 && update(rx_crc,field_in) == 16'hf0b8) begin
                                length <= count-1; valid_frame <= 1;
                            end else rejects <= rejects+1;
                        end
                    end
                end
            end
        end
    end
endmodule
