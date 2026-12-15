# Offline person detector

The bundled [NanoDet-Plus 1.5x 416 model](https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_nanodet)
comes from OpenCV Zoo. The ONNX file is unchanged and distributed under the
included [Apache License 2.0](LICENSE). Its [upstream file pointer](https://raw.githubusercontent.com/opencv/opencv_zoo/main/models/object_detection_nanodet/object_detection_nanodet_2022nov.onnx)
lists this SHA-256 checksum.

```text
4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186  object_detection_nanodet_2022nov.onnx
```

The program uses the person class and runs inference on the Pi through OpenCV.
No network connection or model download is needed at startup.
