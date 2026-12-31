/*
 * TinyASR 薄壳（C ABI）—— 把官方 C 头文件里的「文件模式」包装成 ctypes 好调用的一对函数。
 *
 * 为什么需要这一层：tinyasr 只发布 Rust 静态库（rlib + staticlib），静态库不能被 dlopen，
 * Python 侧无法直接 ctypes；也没有官方 CLI。所以这里用 gcc 把 libtinyasr.a 链接成一个 .so。
 *
 * 由 scripts/build_tinyasr.sh 编译：
 *   gcc -O2 -fPIC -shared -I<tinyasr>/include tinyasr_cli.c <tinyasr>/target/release/libtinyasr.a -lm -o libtinyasr_cli.so
 *
 * 约定：
 *   - 输入 PCM 必须是 16kHz、单声道、float32、范围 [-1,1]（tinyasr 的硬性要求）。
 *   - tasr_transcribe 返回 malloc 出来的 JSON 数组字符串（[{"text","start","end"},...]，秒），
 *     调用方用完必须调 tasr_free_str 释放，否则泄漏。
 *   - 失败返回 NULL，原因写进 err。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tinyasr.h"

typedef struct {
    char *data;
    size_t len;
    size_t cap;
} strbuf;

static int sb_append(strbuf *sb, const char *s) {
    size_t n = strlen(s);
    if (sb->len + n + 1 > sb->cap) {
        size_t cap = sb->cap ? sb->cap * 2 : 4096;
        while (cap < sb->len + n + 1) cap *= 2;
        char *p = (char *)realloc(sb->data, cap);
        if (p == NULL) return 0;
        sb->data = p;
        sb->cap = cap;
    }
    memcpy(sb->data + sb->len, s, n + 1);
    sb->len += n;
    return 1;
}

/* 把 tinyasr_file_next 逐批返回的 JSON 数组拼接成一个数组：[[..],[..]] -> [..] */
static int sb_append_array_items(strbuf *sb, const char *chunk, int *first) {
    const char *p = chunk;
    while (*p == ' ' || *p == '\n' || *p == '\t') p++;
    if (*p != '[') return 1;
    p++;
    while (*p == ' ' || *p == '\n' || *p == '\t' || *p == ',') p++;
    if (*p == ']') return 1;
    size_t n = strlen(p);
    /* 去掉结尾的 ']'（以及它前面的空行/逗号） */
    size_t end = n;
    while (end > 0 && (p[end - 1] == ']' || p[end - 1] == '\n' || p[end - 1] == ' ' || p[end - 1] == '\t')) end--;
    if (*first) {
        *first = 0;
        char *tmp = (char *)malloc(end + 1);
        if (tmp == NULL) return 0;
        memcpy(tmp, p, end);
        tmp[end] = '\0';
        int ok = sb_append(sb, tmp);
        free(tmp);
        return ok;
    }
    if (!sb_append(sb, ",")) return 0;
    char *tmp = (char *)malloc(end + 1);
    if (tmp == NULL) return 0;
    memcpy(tmp, p, end);
    tmp[end] = '\0';
    int ok = sb_append(sb, tmp);
    free(tmp);
    return ok;
}

void *tasr_open(const char *asr_path, const char *vad_path, char *err, size_t err_len) {
    if (asr_path == NULL || vad_path == NULL) {
        if (err && err_len) snprintf(err, err_len, "模型路径为空");
        return NULL;
    }
    return (void *)tinyasr_load_file(asr_path, vad_path, err, err_len);
}

void tasr_close(void *models) { tinyasr_free((tinyasr_models *)models); }

void tasr_free_str(void *s) { free(s); }

const char *tasr_transcribe(void *models, const char *lang, const float *pcm, size_t n, int beam, char *err,
                            size_t err_len) {
    if (models == NULL || lang == NULL || pcm == NULL || n == 0) {
        if (err && err_len) snprintf(err, err_len, "参数为空");
        return NULL;
    }
    tinyasr_file *f = tinyasr_file_new((const tinyasr_models *)models, lang, (uint32_t)(beam < 0 ? 0 : beam), err, err_len);
    if (f == NULL) return NULL;

    strbuf sb = {0};
    if (!sb_append(&sb, "[")) {
        if (err && err_len) snprintf(err, err_len, "内存不足");
        tinyasr_file_free(f);
        free(sb.data);
        return NULL;
    }
    int first = 1;

    /* 分块推送，边推边取已定稿的词，最后 finish 再取剩余 */
    const size_t chunk = 16000; /* 1 秒 */
    for (size_t off = 0; off < n; off += chunk) {
        size_t take = (n - off < chunk) ? (n - off) : chunk;
        tinyasr_file_push(f, pcm + off, take);
        const char *piece;
        while ((piece = tinyasr_file_next(f)) != NULL) {
            if (!sb_append_array_items(&sb, piece, &first)) {
                if (err && err_len) snprintf(err, err_len, "内存不足");
                tinyasr_file_free(f);
                free(sb.data);
                return NULL;
            }
        }
    }
    tinyasr_file_finish(f);
    const char *piece;
    while ((piece = tinyasr_file_next(f)) != NULL) {
        if (!sb_append_array_items(&sb, piece, &first)) {
            if (err && err_len) snprintf(err, err_len, "内存不足");
            tinyasr_file_free(f);
            free(sb.data);
            return NULL;
        }
    }
    tinyasr_file_free(f);
    if (!sb_append(&sb, "]")) {
        free(sb.data);
        return NULL;
    }
    return sb.data; /* 由调用方 tasr_free_str 释放 */
}
