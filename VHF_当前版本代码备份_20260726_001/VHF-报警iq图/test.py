import numpy as np

def generate_test_bin_file(filename="test_signal.bin"):
    fs = 1e6      # 1MHz 采样率
    duration = 2.0 # 生成 2 秒的数据
    t = np.arange(0, duration, 1/fs)
    
    # 1. 生成底噪
    noise = (np.random.randn(len(t)) + 1j * np.random.randn(len(t))) * 0.1
    
    # 2. 生成一个频偏为 200kHz 的突发信号 (模拟真实通信信号)
    f_offset = 200e3
    # 随机生成一些类似 16QAM 的离散符号幅度和相位变化
    symbols = np.repeat(np.random.choice([-3, -1, 1, 3], len(t)//1000), 1000) + \
              1j * np.repeat(np.random.choice([-3, -1, 1, 3], len(t)//1000), 1000)
    # 将符号调制到载波上
    signal = symbols * np.exp(1j * 2 * np.pi * f_offset * t) * 0.2
    
    # 组合信号与噪声
    iq_complex = signal + noise
    
    # 3. 交织 I 和 Q 数据 (非常关键的格式转换)
    # 结果数组长度是复数数组的两倍
    iq_interleaved = np.empty(2 * len(iq_complex), dtype=np.float32)
    iq_interleaved[0::2] = iq_complex.real
    iq_interleaved[1::2] = iq_complex.imag
    
    # 4. 写入二进制文件
    iq_interleaved.tofile(filename)
    print(f"已生成测试文件 {filename}，大小约为 {iq_interleaved.nbytes / 1024 / 1024:.2f} MB")

if __name__ == "__main__":
    generate_test_bin_file()