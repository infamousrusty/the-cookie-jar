/*
 * A radio that SoapySDR knows and that is no RTL-SDR stick. It does not exist. The real
 * SoapySDR loads this file as one of its modules.
 *
 * It has what such sticks do not have: a converter of 12 bits whose own format nobody
 * here reads, two bands with a gap, three fixed sample rates, a gain without steps, and
 * no correction. One signal is at 100.3 MHz, with -40 dBFS at 0 dB of gain.
 */
#include <SoapySDR/Constants.h>
#include <SoapySDR/Device.hpp>
#include <SoapySDR/Formats.hpp>
#include <SoapySDR/Registry.hpp>
#include <chrono>
#include <cmath>
#include <complex>
#include <cstdint>
#include <stdexcept>
#include <thread>

using Clock = std::chrono::steady_clock;

class Other : public SoapySDR::Device
{
public:
    std::string getDriverKey() const override { return "other"; }
    std::string getHardwareKey() const override { return "Other One"; }
    size_t getNumChannels(const int direction) const override { return direction == SOAPY_SDR_RX; }

    std::vector<std::string> getStreamFormats(const int, const size_t) const override
    {
        return {SOAPY_SDR_CS12, SOAPY_SDR_CS16};
    }
    std::string getNativeStreamFormat(const int, const size_t, double &scale) const override
    {
        scale = 2048;
        return SOAPY_SDR_CS12;
    }

    bool hasGainMode(const int, const size_t) const override { return true; }
    void setGainMode(const int, const size_t, const bool wanted) override { automatic = wanted; }
    SoapySDR::Range getGainRange(const int, const size_t) const override { return {-0.5, 40}; }
    void setGain(const int, const size_t, const double wanted) override { gain = wanted; }

    SoapySDR::RangeList getFrequencyRange(const int, const size_t) const override
    {
        return {{64e6, 108e6}, {9e3, 31e6}};
    }
    void setFrequency(const int, const size_t, const double wanted, const SoapySDR::Kwargs &) override
    {
        if (wanted == 99e6) throw std::runtime_error("this one it does not like");
        centre = wanted;
    }
    SoapySDR::RangeList getSampleRateRange(const int, const size_t) const override
    {
        return {{2.5e6, 2.5e6}, {10e6, 10e6}, {1e6, 1e6}};
    }
    void setSampleRate(const int, const size_t, const double wanted) override
    {
        if (wanted == 10e6) throw std::runtime_error("nor this");
        rate = wanted;
    }

    SoapySDR::Stream *setupStream(
        const int, const std::string &format, const std::vector<size_t> &, const SoapySDR::Kwargs &) override
    {
        if (format != SOAPY_SDR_CS16) throw std::runtime_error("another format was promised");
        return reinterpret_cast<SoapySDR::Stream *>(this);
    }
    void closeStream(SoapySDR::Stream *) override {}
    int activateStream(SoapySDR::Stream *, const int, const long long, const size_t) override
    {
        began = Clock::now();
        given = 0;
        return 0;
    }
    int deactivateStream(SoapySDR::Stream *, const int, const long long) override { return 0; }

    int readStream(SoapySDR::Stream *, void *const *buffers, const size_t most, int &flags, long long &time_ns,
        const long timeout_us) override
    {
        flags = 0;
        time_ns = 0;
        const size_t count = std::min<size_t>(most, 4096);
        const auto ready = began + std::chrono::duration<double>((given + count) / rate);
        if (ready > Clock::now() + std::chrono::microseconds(timeout_us)) return SOAPY_SDR_TIMEOUT;
        std::this_thread::sleep_until(ready);
        const double level = 32768 * std::pow(10, (-40 + gain) / 20);
        auto *out = static_cast<std::complex<int16_t> *>(buffers[0]);
        for (size_t i = 0; i < count; i++, given++)
        {
            const auto one = std::polar(level, 2 * M_PI * std::fmod((100.3e6 - centre) / rate * given, 1.0));
            /* The four lowest bits are always zero, because there are only twelve. */
            out[i] = {int16_t(std::lround(one.real() / 16) * 16), int16_t(std::lround(one.imag() / 16) * 16)};
        }
        return int(count);
    }

private:
    bool automatic = true;
    double gain = 0, centre = 100e6, rate = 1e6;
    long long given = 0;
    Clock::time_point began;
};

/* Another one, which can give several formats and has very many steps of gain. */
class Several : public Other
{
public:
    std::vector<std::string> getStreamFormats(const int, const size_t) const override
    {
        return {SOAPY_SDR_CS8, SOAPY_SDR_CF32, SOAPY_SDR_CS16};
    }
    SoapySDR::Range getGainRange(const int, const size_t) const override { return {0, 100, 0.1}; }
};

static SoapySDR::KwargsList find(const SoapySDR::Kwargs &)
{
    SoapySDR::Kwargs one;
    one["product"] = "Other One";
    one["serial"] = "A1";
    return {one};
}

static SoapySDR::Device *make(const SoapySDR::Kwargs &wanted)
{
    if (wanted.count("serial") && wanted.at("serial") != "A1") throw std::runtime_error("no such radio");
    return new Other();
}

static SoapySDR::Device *make_several(const SoapySDR::Kwargs &) { return new Several(); }

static SoapySDR::Registry registered("other", &find, &make, SOAPY_SDR_ABI_VERSION);
static SoapySDR::Registry registered_too("several", &find, &make_several, SOAPY_SDR_ABI_VERSION);
