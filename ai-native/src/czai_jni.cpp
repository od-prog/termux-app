#include <android/log.h>
#include <jni.h>
#include <llama.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <fstream>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

constexpr char LOG_TAG[] = "CZ_G6_POC";
constexpr jint RESULT_COMPLETE = 0;
constexpr jint RESULT_CANCELLED = 1;
constexpr jint RESULT_ERROR = -1;

struct Engine {
    llama_model * model = nullptr;
    llama_context * context = nullptr;
    llama_batch_ext * batch = nullptr;
    llama_sampler * sampler = nullptr;
    const llama_vocab * vocab = nullptr;
    std::atomic<bool> cancel_requested{false};
    std::mutex generation_mutex;
    llama_pos position = 0;
    bool counted = false;

    ~Engine() {
        if (sampler) llama_sampler_free(sampler);
        if (batch) llama_batch_ext_free(batch);
        if (context) llama_free(context);
        if (model) llama_model_free(model);
        if (counted) live_engine_count.fetch_sub(1);
    }

    static std::atomic<jlong> live_engine_count;
};

std::atomic<jlong> Engine::live_engine_count{0};
std::atomic<jlong> next_handle{1};
std::mutex engines_mutex;
std::unordered_map<jlong, std::shared_ptr<Engine>> engines;
std::once_flag backend_once;
thread_local std::string last_error;

void set_error(const std::string & message) {
    last_error = message;
    __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, "%s", message.c_str());
}

std::shared_ptr<Engine> find_engine(jlong handle) {
    std::lock_guard<std::mutex> lock(engines_mutex);
    const auto it = engines.find(handle);
    return it == engines.end() ? nullptr : it->second;
}

std::string from_java(JNIEnv * env, jstring value) {
    if (!value) return {};
    const char * chars = env->GetStringUTFChars(value, nullptr);
    if (!chars) return {};
    std::string result(chars);
    env->ReleaseStringUTFChars(value, chars);
    return result;
}

std::u16string utf8_to_utf16(const std::string & input) {
    std::u16string output;
    for (size_t i = 0; i < input.size();) {
        const unsigned char lead = static_cast<unsigned char>(input[i]);
        uint32_t codepoint = 0xfffd;
        size_t length = 1;
        if (lead < 0x80) {
            codepoint = lead;
        } else if ((lead & 0xe0) == 0xc0 && i + 1 < input.size()) {
            codepoint = ((lead & 0x1f) << 6) |
                        (static_cast<unsigned char>(input[i + 1]) & 0x3f);
            length = 2;
        } else if ((lead & 0xf0) == 0xe0 && i + 2 < input.size()) {
            codepoint = ((lead & 0x0f) << 12) |
                        ((static_cast<unsigned char>(input[i + 1]) & 0x3f) << 6) |
                        (static_cast<unsigned char>(input[i + 2]) & 0x3f);
            length = 3;
        } else if ((lead & 0xf8) == 0xf0 && i + 3 < input.size()) {
            codepoint = ((lead & 0x07) << 18) |
                        ((static_cast<unsigned char>(input[i + 1]) & 0x3f) << 12) |
                        ((static_cast<unsigned char>(input[i + 2]) & 0x3f) << 6) |
                        (static_cast<unsigned char>(input[i + 3]) & 0x3f);
            length = 4;
        }
        i += length;
        if (codepoint <= 0xffff) {
            output.push_back(static_cast<char16_t>(codepoint));
        } else if (codepoint <= 0x10ffff) {
            codepoint -= 0x10000;
            output.push_back(static_cast<char16_t>(0xd800 + (codepoint >> 10)));
            output.push_back(static_cast<char16_t>(0xdc00 + (codepoint & 0x3ff)));
        } else {
            output.push_back(static_cast<char16_t>(0xfffd));
        }
    }
    return output;
}

jstring to_java_string(JNIEnv * env, const std::string & value) {
    const std::u16string utf16 = utf8_to_utf16(value);
    return env->NewString(reinterpret_cast<const jchar *>(utf16.data()),
                          static_cast<jsize>(utf16.size()));
}

size_t complete_utf8_prefix(const std::string & value) {
    size_t i = 0;
    while (i < value.size()) {
        const unsigned char lead = static_cast<unsigned char>(value[i]);
        size_t length = 1;
        if (lead < 0x80) length = 1;
        else if ((lead & 0xe0) == 0xc0) length = 2;
        else if ((lead & 0xf0) == 0xe0) length = 3;
        else if ((lead & 0xf8) == 0xf0) length = 4;
        else { ++i; continue; }
        if (i + length > value.size()) break;
        bool valid = true;
        for (size_t j = 1; j < length; ++j) {
            if ((static_cast<unsigned char>(value[i + j]) & 0xc0) != 0x80) {
                valid = false;
                break;
            }
        }
        i += valid ? length : 1;
    }
    return i;
}

bool emit_pending(JNIEnv * env, jobject listener, jmethodID on_token, std::string & pending) {
    const size_t ready = complete_utf8_prefix(pending);
    if (ready == 0) return true;
    const std::string chunk = pending.substr(0, ready);
    pending.erase(0, ready);
    jstring text = to_java_string(env, chunk);
    if (!text) return false;
    env->CallVoidMethod(listener, on_token, text);
    env->DeleteLocalRef(text);
    return !env->ExceptionCheck();
}

bool add_batch_token(Engine & engine, llama_token token, llama_pos position) {
    llama_batch_ext_clear(engine.batch);
    const int32_t index = llama_batch_ext_add_token(engine.batch, 0, token);
    if (index < 0) return false;
    if (!llama_batch_ext_set_pos(engine.batch, index, &position)) return false;
    return llama_batch_ext_set_output_logits(engine.batch, index, true);
}

} // namespace

extern "C" JNIEXPORT jlong JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeCreate(
        JNIEnv * env, jclass, jstring model_path, jint context_size, jint threads) {
    last_error.clear();
    const std::string path = from_java(env, model_path);
    if (path.empty()) {
        set_error("Model path is empty");
        return 0;
    }
    if (context_size < 128 || context_size > 2048) {
        set_error("Proof-of-concept context must be between 128 and 2048 tokens");
        return 0;
    }

    std::call_once(backend_once, [] { llama_backend_init(); });
    auto engine = std::make_shared<Engine>();

    llama_model_params model_params = llama_model_default_params();
    model_params.n_gpu_layers = 0;
    engine->model = llama_model_load_from_file(path.c_str(), model_params);
    if (!engine->model) {
        set_error("llama_model_load_from_file failed");
        return 0;
    }

    llama_context_params context_params = llama_context_default_params();
    context_params.n_ctx = static_cast<uint32_t>(context_size);
    context_params.n_batch = std::min<uint32_t>(128, static_cast<uint32_t>(context_size));
    context_params.n_ubatch = context_params.n_batch;
    context_params.n_threads = std::max(1, std::min(threads, 4));
    context_params.n_threads_batch = context_params.n_threads;

    engine->context = llama_init_from_model(engine->model, context_params);
    if (!engine->context) {
        set_error("llama_init_from_model failed");
        return 0;
    }
    engine->vocab = llama_model_get_vocab(engine->model);
    engine->batch = llama_batch_ext_init(engine->context);
    if (!engine->batch) {
        set_error("llama_batch_ext_init failed");
        return 0;
    }
    engine->sampler = llama_sampler_chain_init(llama_sampler_chain_default_params());
    if (!engine->sampler) {
        set_error("llama_sampler_chain_init failed");
        return 0;
    }
    llama_sampler_chain_add(engine->sampler, llama_sampler_init_greedy());

    const jlong handle = next_handle.fetch_add(1);
    engine->counted = true;
    Engine::live_engine_count.fetch_add(1);
    {
        std::lock_guard<std::mutex> lock(engines_mutex);
        engines.emplace(handle, engine);
    }
    __android_log_print(ANDROID_LOG_INFO, LOG_TAG,
                        "Loaded model; context=%d threads=%d handle=%lld",
                        context_size, context_params.n_threads,
                        static_cast<long long>(handle));
    return handle;
}

extern "C" JNIEXPORT jint JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeGenerate(
        JNIEnv * env, jclass, jlong handle, jstring prompt_value,
        jint max_tokens, jobject listener) {
    last_error.clear();
    auto engine = find_engine(handle);
    if (!engine || !listener || max_tokens < 1 || max_tokens > 512) {
        set_error("Invalid generation handle, listener, or token limit");
        return RESULT_ERROR;
    }

    std::unique_lock<std::mutex> generation_lock(engine->generation_mutex, std::try_to_lock);
    if (!generation_lock.owns_lock()) {
        set_error("A generation is already active for this model");
        return RESULT_ERROR;
    }

    engine->cancel_requested.store(false);
    const std::string prompt = from_java(env, prompt_value);
    if (prompt.empty()) {
        set_error("Prompt is empty");
        return RESULT_ERROR;
    }

    llama_memory_clear(llama_get_memory(engine->context), true);
    llama_sampler_reset(engine->sampler);
    engine->position = 0;

    const int32_t required = -llama_tokenize(engine->vocab, prompt.c_str(),
            static_cast<int32_t>(prompt.size()), nullptr, 0, true, true);
    if (required <= 0 || required >= static_cast<int32_t>(llama_n_ctx(engine->context))) {
        set_error("Prompt tokenization failed or prompt exceeds context");
        return RESULT_ERROR;
    }
    std::vector<llama_token> prompt_tokens(static_cast<size_t>(required));
    const int32_t tokenized = llama_tokenize(engine->vocab, prompt.c_str(),
            static_cast<int32_t>(prompt.size()), prompt_tokens.data(),
            static_cast<int32_t>(prompt_tokens.size()), true, true);
    if (tokenized < 0) {
        set_error("llama_tokenize failed");
        return RESULT_ERROR;
    }
    prompt_tokens.resize(static_cast<size_t>(tokenized));

    llama_batch_ext_clear(engine->batch);
    for (size_t i = 0; i < prompt_tokens.size(); ++i) {
        const int32_t index = llama_batch_ext_add_token(engine->batch, 0, prompt_tokens[i]);
        const llama_pos position = static_cast<llama_pos>(i);
        if (index < 0 || !llama_batch_ext_set_pos(engine->batch, index, &position) ||
                !llama_batch_ext_set_output_logits(engine->batch, index, i + 1 == prompt_tokens.size())) {
            set_error("Could not prepare prompt batch");
            return RESULT_ERROR;
        }
    }
    if (llama_process(engine->context, LLAMA_PROCESS_TYPE_DECODE, engine->batch) != 0) {
        set_error("llama_process failed while evaluating the prompt");
        return RESULT_ERROR;
    }
    engine->position = static_cast<llama_pos>(prompt_tokens.size());

    jclass listener_class = env->GetObjectClass(listener);
    if (!listener_class) return RESULT_ERROR;
    const jmethodID on_token = env->GetMethodID(listener_class, "onToken", "(Ljava/lang/String;)V");
    env->DeleteLocalRef(listener_class);
    if (!on_token) {
        set_error("Token listener must expose public void onToken(String)");
        return RESULT_ERROR;
    }

    std::string pending_utf8;
    for (jint generated = 0; generated < max_tokens; ++generated) {
        if (engine->cancel_requested.load()) {
            emit_pending(env, listener, on_token, pending_utf8);
            return RESULT_CANCELLED;
        }

        const llama_token token = llama_sampler_sample(engine->sampler, engine->context, -1);
        if (llama_vocab_is_eog(engine->vocab, token)) break;

        std::vector<char> piece(256);
        int32_t piece_size = llama_token_to_piece(engine->vocab, token, piece.data(),
                                                   static_cast<int32_t>(piece.size()), 0, true);
        if (piece_size < 0) {
            piece.resize(static_cast<size_t>(-piece_size) + 1);
            piece_size = llama_token_to_piece(engine->vocab, token, piece.data(),
                                               static_cast<int32_t>(piece.size()), 0, true);
        }
        if (piece_size < 0) {
            set_error("llama_token_to_piece failed");
            return RESULT_ERROR;
        }
        if (piece_size > 0) {
            pending_utf8.append(piece.data(), static_cast<size_t>(piece_size));
            if (!emit_pending(env, listener, on_token, pending_utf8)) {
                set_error("Java token callback failed");
                return RESULT_ERROR;
            }
        }
        if (engine->cancel_requested.load()) {
            emit_pending(env, listener, on_token, pending_utf8);
            return RESULT_CANCELLED;
        }

        if (engine->position + 1 >= static_cast<llama_pos>(llama_n_ctx(engine->context))) break;
        if (!add_batch_token(*engine, token, engine->position) ||
                llama_process(engine->context, LLAMA_PROCESS_TYPE_DECODE, engine->batch) != 0) {
            set_error("llama_process failed while decoding a generated token");
            return RESULT_ERROR;
        }
        ++engine->position;
    }

    if (!pending_utf8.empty()) {
        pending_utf8.append("\xef\xbf\xbd");
        emit_pending(env, listener, on_token, pending_utf8);
    }
    return engine->cancel_requested.load() ? RESULT_CANCELLED : RESULT_COMPLETE;
}

extern "C" JNIEXPORT void JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeCancel(JNIEnv *, jclass, jlong handle) {
    auto engine = find_engine(handle);
    if (engine) engine->cancel_requested.store(true);
}

extern "C" JNIEXPORT void JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeDestroy(JNIEnv *, jclass, jlong handle) {
    std::shared_ptr<Engine> engine;
    {
        std::lock_guard<std::mutex> lock(engines_mutex);
        const auto it = engines.find(handle);
        if (it == engines.end()) return;
        engine = it->second;
        engine->cancel_requested.store(true);
        engines.erase(it);
    }
    engine.reset();
}

extern "C" JNIEXPORT jstring JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeLastError(JNIEnv * env, jclass) {
    return to_java_string(env, last_error);
}

extern "C" JNIEXPORT jlong JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeLiveEngineCount(JNIEnv *, jclass) {
    return Engine::live_engine_count.load();
}

extern "C" JNIEXPORT jstring JNICALL
Java_com_termux_app_ai_poc_NativeInference_nativeProcessMemoryStats(JNIEnv * env, jclass) {
    std::ifstream status("/proc/self/status");
    std::string line;
    std::string result;
    while (std::getline(status, line)) {
        if (line.rfind("VmRSS:", 0) == 0 || line.rfind("VmHWM:", 0) == 0) result += line + "\n";
    }
    return to_java_string(env, result);
}
