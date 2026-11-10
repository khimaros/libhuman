/* the c interface to libhuman. values are (wait_ms, x, y) triples in one flat array. */

#ifndef LIBHUMAN_H
#define LIBHUMAN_H

#include <stddef.h>
#include <stdint.h>

typedef struct Model Model;

Model *libhuman_load(const char *path, uint64_t seed);
Model *libhuman_load_text(const char *text, uint64_t seed);
void libhuman_free(Model *model);
/* runs one primitive from a json request, and returns json holding "ok" or "error". */
char *libhuman_call(Model *model, const char *request);
void libhuman_string_free(char *text);
double *libhuman_reach(Model *model, double x0, double y0, double x1, double y1, double width,
                       double height, size_t *length);
void libhuman_values_free(double *values, size_t length);

#endif
