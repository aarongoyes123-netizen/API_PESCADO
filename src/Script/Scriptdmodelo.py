import os

# ---- Ahorro de memoria: deben definirse ANTES de importar numpy/cv2/torch ----
# Render gratuito tiene 512 MB. Cada hilo extra de PyTorch/OpenMP reserva
# su propia memoria; con 1 hilo el consumo baja bastante (CPU de Render es 0.1).
os.environ["YOLO_CONFIG_DIR"] = "/tmp"  # configuracion de YOLO
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

import sys
import gc
import json
import resource
import cv2
import numpy as np

cv2.setNumThreads(1)


def memoria_mb():
    # Pico de memoria del proceso Python (en Linux ru_maxrss viene en KB)
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


print("Python iniciado", file=sys.stderr, flush=True)

from ultralytics import YOLO
import torch
torch.set_num_threads(1)
torch.set_num_interop_threads(1)
print(f"YOLO importado (memoria: {memoria_mb():.0f} MB)", file=sys.stderr, flush=True)

print("Importando LiteRT...", file=sys.stderr, flush=True)
from ai_edge_litert.interpreter import Interpreter
print("LiteRT importado", file=sys.stderr, flush=True)

print("Cargando YOLO...", file=sys.stderr, flush=True)
modelo_yolo = YOLO("src/modelos/best.pt")
print(f"YOLO cargado correctamente (memoria: {memoria_mb():.0f} MB)", file=sys.stderr, flush=True)

print("Cargando modelo TFLite...", file=sys.stderr, flush=True)
interpreter = Interpreter(
    model_path="src/modelos/modelo_clasificacion.tflite",
    num_threads=1
)
interpreter.allocate_tensors()

input_details = interpreter.get_input_details()
output_details = interpreter.get_output_details()

print(f"Modelo TFLite cargado correctamente (memoria: {memoria_mb():.0f} MB)", file=sys.stderr, flush=True)

class_names = [
    "deteriorado",
    "fresco",
    "regular"
]


def clasificar_imagen(imagen):
    imagen = cv2.resize(imagen, (224, 224))  # redimensiona la imagen a 224x224 pixeles
    imagen = cv2.cvtColor(imagen, cv2.COLOR_BGR2RGB)  # convierte la imagen de BGR a RGB
    imagen = imagen.astype(np.float32)
    imagen = np.expand_dims(imagen, axis=0)

    interpreter.set_tensor(input_details[0]["index"], imagen)  # carga la imagen en la entrada del modelo
    interpreter.invoke()  # ejecuta la inferencia del modelo

    pred = interpreter.get_tensor(output_details[0]["index"])[0]

    indice = int(np.argmax(pred))
    confianza = float(pred[indice])
    probabilidades = {class_names[i]: round(float(pred[i]) * 100, 2) for i in range(len(class_names))}

    return class_names[indice], confianza, probabilidades


def detectar_regiones(ruta_imagen):
    imagen = cv2.imread(ruta_imagen)  # lee la imagen desde la ruta especificada
    if imagen is None:
        return None, []

    # Igual que el script de prueba: conf=0.20 y SOLO la mejor deteccion de cada clase
    resultados = modelo_yolo.predict(imagen, conf=0.20, verbose=False)
    mejores = {}  # nombre_clase -> region con mayor confianza

    for resultado in resultados:
        for box in resultado.boxes:
            clase = int(box.cls[0])
            nombre = resultado.names[clase]
            confianza = float(box.conf[0])
            if nombre in mejores and confianza <= mejores[nombre]["confianza_deteccion"]:
                continue

            x1, y1, x2, y2 = map(int, box.xyxy[0])
            x1 = max(0, x1)
            y1 = max(0, y1)
            x2 = min(imagen.shape[1], x2)
            y2 = min(imagen.shape[0], y2)

            roi = imagen[y1:y2, x1:x2]
            if roi.size == 0:
                continue

            mejores[nombre] = {
                "clase": nombre,
                "confianza_deteccion": confianza,
                "caja": [x1, y1, x2, y2],
                "roi": roi
            }

    return imagen, list(mejores.values())


def procesar_imagen(ruta_imagen):
    imagen, regiones = detectar_regiones(ruta_imagen)

    if imagen is None:
        return {
            "success": False,
            "mensaje": "No se pudo abrir la imagen."
        }

    resultados = []

    for region in regiones:
        clase_detectada = region["clase"]
        roi = region["roi"]

        clase_predicha, confianza, probabilidades = clasificar_imagen(roi)

        resultados.append({
            "objeto_detectado": clase_detectada,
            "confianza_deteccion": round(region["confianza_deteccion"] * 100, 2),
            "clasificacion": clase_predicha,
            "confianza_clasificacion": round(confianza * 100, 2),
            "probabilidades": probabilidades,   # las 3 clases, para analizar
            "caja": region["caja"]              # [x1, y1, x2, y2] de YOLO
        })

    return {
        "success": True,
        "cantidad_objetos": len(resultados),
        "resultados": resultados
    }


def modo_servidor():
    """Modelos ya cargados: lee una ruta por linea y responde un JSON por linea."""
    print(json.dumps({"listo": True}), flush=True)
    for linea in sys.stdin:
        ruta = linea.strip()
        if not ruta:
            continue
        try:
            with torch.inference_mode():
                respuesta = procesar_imagen(ruta)
        except Exception as e:
            respuesta = {"success": False, "mensaje": str(e)}
        print(json.dumps(respuesta), flush=True)
        # Liberar los recortes e imagenes de esta foto antes de la siguiente
        gc.collect()
        print(f"Analisis terminado (pico de memoria: {memoria_mb():.0f} MB)", file=sys.stderr, flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "--servidor":
            modo_servidor()
            sys.exit(0)

        if len(sys.argv) < 2:
            print(json.dumps({
                "success": False,
                "mensaje": "No se recibio la ruta de la imagen."
            }))
            sys.exit()

        # Modo anterior (una imagen por ejecucion), util para pruebas manuales
        ruta = sys.argv[1]
        respuesta = procesar_imagen(ruta)
        print(json.dumps(respuesta))

    except Exception as e:
        print(json.dumps({
            "success": False,
            "mensaje": str(e)
        }))
